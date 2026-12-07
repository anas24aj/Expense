"""Household, members, invites, contacts, people balances and phones (docs/brain/api-v3.md, "Household & people")."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from api import auth, emailer, valid
from api.app import DIST, ApiError, route
from api.db import Scoped, new_id, now, per_request

RELATIONS = {'self', 'spouse', 'parent', 'child', 'sibling', 'other'}
ROLES = {'admin', 'member', 'viewer'}  # 'owner' is only the household's creator
PLATFORMS = {'iphone', 'android', 'other'}
# How a purpose moves a person's balance: + they owe you more, - less (or you owe them).
PERSON_SIGN = {'lend': 1, 'repaid': -1, 'borrow': -1, 'repay': 1}


# ---------- shapes ----------

def member_view(db, m):
    email = None
    if m['user_id']:
        u = db.one('SELECT email FROM users WHERE id = :id', id=m['user_id'])
        email = u and u['email']
    else:
        inv = db.one('SELECT email FROM invites WHERE member_id = :m AND household_id = :h AND accepted_at IS NULL ORDER BY expires_at DESC',
                     m=m['id'], h=m['household_id'])
        email = inv and inv['email']
    return {'id': m['id'], 'display_name': m['display_name'], 'relation': m['relation'], 'role': m['role'], 'user_id': m['user_id'], 'email': email,
            'photo': photo_url('member', m)}


def photo_url(kind, row):
    """Where the app loads a person's photo: the cached /api/photo endpoint, versioned by the image so a change shows at once."""
    p = row.get('photo')
    return f"/api/photo/{kind}/{row['id']}?v={hashlib.sha1(p.encode()).hexdigest()[:12]}" if p else None


@route('GET', '/api/photo/{kind}/{id}')
def get_photo(req):
    """One person's photo as an image, for the household only (private cache): lists carry the URL, not the bytes."""
    table = {'member': 'members', 'contact': 'contacts'}.get(req.params['kind'])
    row = table and req.hh.get(table, valid.ident(req.params['id'], req.params['kind']))
    if not row or not row.get('photo'):
        raise ApiError(404, 'no photo')
    head, data = row['photo'].split(',', 1)
    req.headers_out.append(('Cache-Control', 'private, max-age=31536000, immutable'))
    return 200, base64.b64decode(data), head[5:].split(';')[0]


def _photo(v):
    """A small inline image only: no remote URLs (they'd leak who views the page), at most ~64 KB."""
    if not v:
        return None
    if not isinstance(v, str) or len(v) > 90_000 or not re.fullmatch(r'data:image/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+', v):
        raise ApiError(400, 'photo must be a data:image/jpeg|png|webp;base64 URL under 64 KB')
    return v


def on_app(db, email):
    return bool(email) and bool(db.one('SELECT id FROM users WHERE email = :e', e=email.lower()))


def contact_view(db, c):
    return {'id': c['id'], 'name': c['name'], 'email': c['email'], 'phone': c['phone'], 'on_app': on_app(db, c['email']), 'photo': photo_url('contact', c)}


def invite_view(req, inv):
    token = auth.link_token(req.db, 'invite', inv['id'])
    return {'id': inv['id'], 'email': inv['email'], 'role': inv['role'], 'member_id': inv['member_id'], 'expires_at': inv['expires_at'],
            'link': f'{auth.base_url(req)}/join?t={token}'}


def _member(req, mid):
    m = req.hh.one('SELECT * FROM members WHERE id = :id AND household_id = :hid AND removed_at IS NULL', id=valid.ident(mid, 'member'))
    if not m:
        raise ApiError(404, 'member not found')
    return m


def _contact(req, cid):
    c = req.hh.one('SELECT * FROM contacts WHERE id = :id AND household_id = :hid AND removed_at IS NULL', id=valid.ident(cid, 'contact'))
    if not c:
        raise ApiError(404, 'contact not found')
    return c


def person_of(req, p):
    """Validate {kind: member|contact, id} against the current household; returns (member_id, contact_id)."""
    if not isinstance(p, dict):
        raise ApiError(400, 'person must be {kind, id}')
    kind = valid.choice(p.get('kind'), {'member', 'contact'}, 'person.kind')
    return (_member(req, p.get('id'))['id'], None) if kind == 'member' else (None, _contact(req, p.get('id'))['id'])


# ---------- household ----------

@route('GET', '/api/households/current')
def current(req):
    db, admin = req.db, req.member['role'] in ('owner', 'admin')
    h = db.one('SELECT * FROM households WHERE id = :id', id=req.hh.hid)
    out = {'household': auth.household_view(h),
           'members': [member_view(db, m) for m in req.hh.run('SELECT * FROM members WHERE household_id = :hid AND removed_at IS NULL ORDER BY created_at, id')],
           'contacts': [contact_view(db, c) for c in req.hh.run('SELECT * FROM contacts WHERE household_id = :hid AND removed_at IS NULL ORDER BY name')],
           'invites': [invite_view(req, i) for i in req.hh.run('SELECT * FROM invites WHERE household_id = :hid AND accepted_at IS NULL AND expires_at > :t ORDER BY expires_at', t=now())]
           if admin else []}
    out['mail'] = emailer.configured()
    return out


@route('PATCH', '/api/households/current', auth='admin')
def patch_household(req):
    b, cols = req.json, {}
    if 'name' in b:
        cols['name'] = valid.text(b['name'], 'name')
    for k in ('base_currency', 'home_currency'):
        if k in b:
            cols[k] = valid.currency(b[k], k)
    if 'timezone' in b:
        try:
            ZoneInfo(b['timezone'] if isinstance(b['timezone'], str) and len(b['timezone']) < 60 else '')
        except (ZoneInfoNotFoundError, ValueError):
            raise ApiError(400, 'timezone must be like Asia/Riyadh')
        cols['timezone'] = b['timezone']
    if cols:
        req.db.run(f'UPDATE households SET {", ".join(f"{k} = :{k}" for k in cols)} WHERE id = :id', id=req.hh.hid, **cols)
    return auth.household_view(req.db.one('SELECT * FROM households WHERE id = :id', id=req.hh.hid))


@route('POST', '/api/households', auth='user')
def new_household(req):
    with req.db.tx():
        h = auth.create_household(req.db, req.user, valid.text(req.json.get('name'), 'name'))
    return 201, auth.household_view(h)


@route('POST', '/api/households/switch', auth='user')
def switch(req):
    hid = req.json.get('household_id')
    if not any(m['household_id'] == hid for m in auth.memberships(req.db, req.user['id'])):
        raise ApiError(404, 'household not found')
    req.set_cookie('hh', hid, auth.SESSION_DAYS * 86400)
    req.cookies['hh'] = hid
    return auth.me(req)


# ---------- members and invites ----------

def _invite(req, email, role, member_id=None):
    inv = req.hh.insert('invites', email=email, role=role, member_id=member_id, token_hash='', created_by=req.user['id'],
                        expires_at=(datetime.now(timezone.utc) + timedelta(days=auth.INVITE_DAYS)).isoformat(timespec='seconds'))
    req.hh.update('invites', inv['id'], token_hash=auth.sha(auth.link_token(req.db, 'invite', inv['id'])))
    return _send_invite(req, inv)


def _send_invite(req, inv):
    view = invite_view(req, inv)
    h = req.db.one('SELECT name FROM households WHERE id = :id', id=req.hh.hid)
    emailer.send(inv['email'], f"Join {h['name']}", f"{req.user['name']} invited you to share money with {h['name']}.\n{view['link']}")
    return view


@route('POST', '/api/members', auth='admin')
def add_member(req):
    b = req.json
    name, relation = valid.text(b.get('display_name'), 'display_name'), valid.choice(b.get('relation'), RELATIONS, 'relation', 'other')
    role = valid.choice(b.get('role'), ROLES, 'role', 'member')
    email = auth._email(b['email']) if b.get('email') else None
    m = req.hh.insert('members', display_name=name, relation=relation, role=role, user_id=None, created_at=now())
    out = member_view(req.db, req.hh.get('members', m['id']))
    if email:
        out['invite'] = _invite(req, email, role, m['id'])
        out['email'] = email
    return 201, out


@route('PATCH', '/api/members/{id}', auth='admin')
def patch_member(req):
    m, b, cols = _member(req, req.params['id']), req.json, {}
    if 'display_name' in b:
        cols['display_name'] = valid.text(b['display_name'], 'display_name')
    if 'relation' in b:
        cols['relation'] = valid.choice(b['relation'], RELATIONS, 'relation')
    if 'role' in b:
        if m['role'] == 'owner':
            raise ApiError(403, "the owner's role can't change")
        cols['role'] = valid.choice(b['role'], ROLES, 'role')
    if 'photo' in b:
        cols['photo'] = _photo(b['photo'])
    req.hh.update('members', m['id'], **cols)
    out = member_view(req.db, req.hh.get('members', m['id']))
    if b.get('email') and not m['user_id']:
        out['invite'] = _invite(req, auth._email(b['email']), cols.get('role', m['role']), m['id'])
    return out


@route('DELETE', '/api/members/{id}', auth='admin')
def remove_member(req):
    m = _member(req, req.params['id'])
    if m['role'] == 'owner':
        raise ApiError(403, "the household's owner can't be removed")
    req.hh.update('members', m['id'], removed_at=now())
    req.hh.run('UPDATE devices SET revoked_at = :t WHERE household_id = :hid AND member_id = :m AND revoked_at IS NULL', t=now(), m=m['id'])
    req.hh.run('DELETE FROM mcp_keys WHERE household_id = :hid AND user_id = :u', u=m['user_id'] or '')
    if m['user_id']:
        auth.end_sessions(req.db, m['user_id'])
    return {'id': m['id'], 'deleted': True}


@route('POST', '/api/members/{id}/reset-code', auth='admin')
def member_reset_code(req):
    """No mail set up: the owner gets a one-time code to read to a member who forgot their password. Only for an account
    that lives in this household alone, so an owner can't reach another household's data through it."""
    m = _member(req, req.params['id'])
    if req.member['role'] != 'owner':
        raise ApiError(403, 'only the owner can make a reset code')
    if not m['user_id'] or m['role'] == 'owner':
        raise ApiError(400, 'this member has no login to reset')
    if len(auth.memberships(req.db, m['user_id'])) > 1:
        raise ApiError(403, 'this person also belongs to another household: they reset by email, or ask an admin of the app')
    return 201, {'code': auth.reset_code(req.db, m['user_id']), 'expires_minutes': auth.RESET_MINUTES}


def _open_invite(req):
    inv = req.hh.one('SELECT * FROM invites WHERE id = :id AND household_id = :hid AND accepted_at IS NULL', id=valid.ident(req.params['id'], 'invite'))
    if not inv:
        raise ApiError(404, 'invite not found')
    return inv


@route('POST', '/api/invites/{id}/resend', auth='admin')
def resend_invite(req):
    inv = _open_invite(req)
    exp = (datetime.now(timezone.utc) + timedelta(days=auth.INVITE_DAYS)).isoformat(timespec='seconds')
    req.hh.update('invites', inv['id'], expires_at=exp)
    return _send_invite(req, {**inv, 'expires_at': exp})


@route('DELETE', '/api/invites/{id}', auth='admin')
def delete_invite(req):
    inv = _open_invite(req)
    req.hh.run('DELETE FROM invites WHERE id = :id AND household_id = :hid', id=inv['id'])
    return {'id': inv['id'], 'deleted': True}


@route('GET', '/api/invites/{token}/preview', auth='public')
def preview_invite(req):
    inv = auth.invite_by_token(req.db, req.params['token'])
    if not inv:
        raise ApiError(404, 'this invite link has expired or was already used')
    h = req.db.one('SELECT name FROM households WHERE id = :id', id=inv['household_id'])
    u = req.db.one('SELECT name FROM users WHERE id = :id', id=inv['created_by'])
    return {'household_name': h['name'], 'invited_by': u['name'] if u else '', 'email': inv['email']}


# ---------- contacts ----------

def _contact_fields(b, partial=False):
    cols = {}
    if 'name' in b or not partial:
        cols['name'] = valid.text(b.get('name'), 'name')
    if 'email' in b:
        cols['email'] = auth._email(b['email']) if b['email'] else ''
    if 'phone' in b:
        cols['phone'] = valid.text(b['phone'], 'phone', 30, required=False)
    if 'photo' in b:
        cols['photo'] = _photo(b['photo'])
    return cols


@route('POST', '/api/contacts')
def add_contact(req):
    cols = {'email': '', 'phone': '', **_contact_fields(req.json)}
    c = req.hh.insert('contacts', created_at=now(), **cols)
    return 201, contact_view(req.db, req.hh.get('contacts', c['id']))


@route('PATCH', '/api/contacts/{id}')
def patch_contact(req):
    c = _contact(req, req.params['id'])
    req.hh.update('contacts', c['id'], **_contact_fields(req.json, partial=True))
    return contact_view(req.db, req.hh.get('contacts', c['id']))


@route('DELETE', '/api/contacts/{id}')
def delete_contact(req):
    c = _contact(req, req.params['id'])
    req.hh.update('contacts', c['id'], removed_at=now())
    return {'id': c['id'], 'deleted': True}


@route('POST', '/api/contacts/{id}/invite')
def invite_contact(req):
    """Email a contact a sign-up link. They get their own household; what they share with this one shows under Shared
    once they sign up or sign in through this link (its token links the contact to their account; an email address
    alone proves nothing), so it never opens this household's books to them."""
    c = _contact(req, req.params['id'])
    if not c['email']:
        raise ApiError(400, 'add their email first')
    token = auth.contact_token(req.db, c['id'])
    link = f"{auth.base_url(req)}/signup?invite={token}"
    sent = emailer.send(c['email'], f"{req.user['name']} shares money with you", f"{req.user['name']} added you to share costs on the app. "
                        f"Sign up through this link to see what you share:\n{link}\n\nAlready on the app? Sign in here instead:\n"
                        f"{auth.base_url(req)}/signin?invite={token}")
    return {'email': c['email'], 'link': link, 'sent': sent}


# ---------- people and what they owe ----------

def settle_key(kind, pid, cur):
    return f'settled.{kind}.{pid}.{cur}'


def after_settle(cutoff, day, created_at, tz=None):
    """Whether a movement counts after the last settle-up (`cutoff`, when it was done, UTC): by the transaction's day
    (in the household's timezone), so an old loan imported later stays settled; on the settle-up day itself, only what
    was recorded after it."""
    if not cutoff:
        return True
    try:
        local = datetime.fromisoformat(cutoff).astimezone(ZoneInfo(tz or 'Asia/Riyadh')).date().isoformat()
    except (ValueError, ZoneInfoNotFoundError):
        local = cutoff[:10]
    return day > local or (day == local and (created_at or '') > cutoff)


def _tz(hh):
    return (hh.db.one('SELECT timezone FROM households WHERE id = :id', id=hh.hid) or {}).get('timezone')


@per_request
def balances(hh):
    """{(kind, id): {currency: net minor}}: + they owe the household, - it owes them. Unsettled splits of the household's
    payments, lend/repaid/borrow/repay movements and shared costs (plan.shared_costs: asset sharers, commitment sharers)
    after the last settle-up with that person, spending on a card they used (plan.borrowed), and rent pots."""
    from api import plan
    out, tz = defaultdict(lambda: defaultdict(int)), _tz(hh)
    for s in hh.run('SELECT s.member_id, s.contact_id, s.share_minor, t.currency, t.direction FROM splits s JOIN transactions t ON t.id = s.txn_id '
                    'WHERE s.household_id = :hid AND t.household_id = :hid AND s.settled_at IS NULL AND t.deleted_at IS NULL'):
        key = ('member', s['member_id']) if s['member_id'] else ('contact', s['contact_id'])
        out[key][s['currency']] += s['share_minor'] if s['direction'] == 'debit' else -s['share_minor']
    cutoffs = {r['key']: r['value'] for r in hh.run("SELECT key, value FROM settings WHERE household_id = :hid AND key LIKE 'settled.%'")}
    for r in hh.run("SELECT m.purpose, m.person_member_id, m.person_contact_id, t.amount_minor, t.currency, t.day, t.created_at FROM txn_meta m "
                    "JOIN transactions t ON t.id = m.txn_id WHERE m.household_id = :hid AND t.household_id = :hid AND t.deleted_at IS NULL "
                    "AND m.purpose IN ('lend', 'repaid', 'borrow', 'repay')"):
        key = ('member', r['person_member_id']) if r['person_member_id'] else ('contact', r['person_contact_id']) if r['person_contact_id'] else None
        if key and after_settle(cutoffs.get(settle_key(*key, r['currency'])), r['day'], r['created_at'], tz):
            out[key][r['currency']] += PERSON_SIGN[r['purpose']] * r['amount_minor']
    for r in plan.borrowed(hh).values():
        key = ('member', r['member_id']) if r['member_id'] else ('contact', r['contact_id'])
        if r['purpose'] == 'lend' and after_settle(cutoffs.get(settle_key(*key, r['currency'])), r['day'], r['txn_created_at'], tz):
            out[key][r['currency']] += r['amount_minor']
    for c in plan.shared_costs(hh):
        if after_settle(cutoffs.get(settle_key(*c['key'], c['currency'])), c['day'], c['created_at'], tz):
            out[c['key']][c['currency']] += c['minor']
    for p in _pots(hh):  # a co-owner's part of what a shared pot overspent (the household paid it)
        for s in p['shares']:
            out[('member', s['member_id']) if s['member_id'] else ('contact', s['contact_id'])][p['fund']['currency']] += p['owes'][s['member_id'] or s['contact_id']]
    return out


def remind_key(kind, pid, cur):
    return f'remind.{kind}.{pid}.{cur}'


@per_request
def lending(hh):
    """{(kind, id): {currency: {...}}}: each lend (and borrow) since the last settle-up with that person, matched to what came
    back: a repayment or deposit link first, then oldest first (FIFO). Gifts and paid services are spend, never owed.
    open is signed like balances(): + they owe the household. Only lend/repaid/borrow/repay rows (People's balance adds splits etc.)."""
    tz = _tz(hh)
    cut = {r['key']: r['value'] for r in hh.run("SELECT key, value FROM settings WHERE household_id = :hid AND (key LIKE 'settled.%' OR key LIKE 'remind.%')")}
    pairs = {frozenset((l['from_txn'], l['to_txn'])) for l in hh.run("SELECT from_txn, to_txn FROM txn_links WHERE household_id = :hid AND kind IN ('repayment', 'deposit')")}
    groups = defaultdict(list)
    for r in hh.run("SELECT t.id, t.day, t.created_at, t.amount_minor, t.currency, t.merchant, t.merchant_raw, m.purpose, m.person_member_id, m.person_contact_id "
                    "FROM txn_meta m JOIN transactions t ON t.id = m.txn_id WHERE m.household_id = :hid AND t.household_id = :hid AND t.deleted_at IS NULL "
                    "AND m.purpose IN ('lend', 'repaid', 'borrow', 'repay') ORDER BY t.day, t.created_at, t.id"):
        key = ('member', r['person_member_id']) if r['person_member_id'] else ('contact', r['person_contact_id']) if r['person_contact_id'] else None
        if key and after_settle(cut.get(settle_key(*key, r['currency'])), r['day'], r['created_at'], tz):
            groups[(key, r['currency'])].append(r)
    out = defaultdict(dict)
    for (key, cur), rows in groups.items():
        def match(out_p, back_p):
            loans = [{'txn_id': r['id'], 'day': r['day'], 'what': r['merchant'] or r['merchant_raw'], 'left': r['amount_minor'], 'amount': r['amount_minor'],
                      'repayments': []} for r in rows if r['purpose'] == out_p]
            backs = [{'id': r['id'], 'day': r['day'], 'left': r['amount_minor']} for r in rows if r['purpose'] == back_p]
            for linked in (True, False):
                for b in backs:
                    for l in loans:
                        if b['left'] and l['left'] and (not linked or frozenset((l['txn_id'], b['id'])) in pairs):
                            n = min(b['left'], l['left'])
                            b['left'] -= n
                            l['left'] -= n
                            l['repayments'].append({'txn_id': b['id'], 'day': b['day'], 'amount': valid.money(n, cur)})
            items = [{'txn_id': l['txn_id'], 'day': l['day'], 'what': l['what'], 'amount': valid.money(l['amount'], cur),
                      'returned': valid.money(l['amount'] - l['left'], cur), 'open': valid.money(l['left'], cur),
                      'repayments': sorted(l['repayments'], key=lambda x: x['day'])} for l in loans]
            return items, sum(l['left'] for l in loans) - sum(b['left'] for b in backs)  # backs left over: paid back more than recorded
        lent, owed_to_me = match('lend', 'repaid')
        borrowed, owed_by_me = match('borrow', 'repay')
        out[key][cur] = {'currency': cur, 'open': valid.money(owed_to_me - owed_by_me, cur), 'remind_on': cut.get(remind_key(*key, cur)),
                         'lent': lent, 'borrowed': borrowed}
    return out


def _pots(hh):
    from api import insights, plan
    h = hh.db.one('SELECT timezone FROM households WHERE id = :id', id=hh.hid) or {}
    return plan.pots(hh, insights.today_in(h.get('timezone')))


def _monthly(rows):
    """One Money from {currency: minor}: the biggest currency (a person is supported in one currency in practice)."""
    rows = {c: m for c, m in rows.items() if m}
    if not rows:
        return None
    cur = max(rows, key=rows.get)
    return valid.money(rows[cur], cur)


def people(hh, db):
    bal, month = balances(hh), now()[:7]
    rent_due = defaultdict(lambda: defaultdict(int))  # tenant -> rent still owed for past months
    for p in _pots(hh):
        rent_due[p['fund']['tenant_contact_id']][p['fund']['currency']] += len(p['calc']['missing']) * p['fund']['rent_minor']
    support, plan = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    for r in hh.run("SELECT m.person_member_id AS p, t.amount_minor, t.currency FROM txn_meta m JOIN transactions t ON t.id = m.txn_id "
                    "WHERE m.household_id = :hid AND t.household_id = :hid AND m.purpose = 'support' AND t.deleted_at IS NULL "
                    "AND t.day >= :a AND t.day <= :b AND t.direction = 'debit'", a=month + '-01', b=month + '-31'):
        if r['p']:
            support[r['p']][r['currency']] += r['amount_minor']
    for c in hh.run("SELECT for_member_id, amount_minor, currency, cycle_months FROM commitments WHERE household_id = :hid AND kind = 'support' "
                    "AND ended_at IS NULL AND cycle_months > 0"):
        if c['for_member_id']:
            plan[c['for_member_id']][c['currency']] += c['amount_minor'] // c['cycle_months']

    def owe(key, sign):
        return [valid.money(sign * v, c) for c, v in sorted(bal[key].items()) if sign * v > 0]
    items = []
    for m in hh.run('SELECT * FROM members WHERE household_id = :hid AND removed_at IS NULL ORDER BY created_at, id'):
        k = ('member', m['id'])
        items.append({'kind': 'member', 'id': m['id'], 'name': m['display_name'], 'relation': m['relation'], 'role': m['role'],
                      'on_app': bool(m['user_id']), 'owes_you': owe(k, 1), 'you_owe': owe(k, -1),
                      'support_month': _monthly(support[m['id']]), 'support_plan': _monthly(plan[m['id']]), 'photo': photo_url('member', m)})
    for c in hh.run('SELECT * FROM contacts WHERE household_id = :hid AND removed_at IS NULL ORDER BY name'):
        k = ('contact', c['id'])
        items.append({'kind': 'contact', 'id': c['id'], 'name': c['name'], 'relation': 'other', 'role': None, 'on_app': on_app(db, c['email']),
                      'owes_you': owe(k, 1), 'you_owe': owe(k, -1), 'support_month': None, 'support_plan': None,
                      'rent_due': _monthly(rent_due[c['id']]), 'photo': photo_url('contact', c)})
    return items


@route('GET', '/api/people')
def get_people(req):
    return {'items': people(req.hh, req.db)}


def _person(req):
    mid, cid = person_of(req, {'kind': req.params['kind'], 'id': req.params['id']})
    return ('member', mid) if mid else ('contact', cid)


@route('GET', '/api/people/{kind}/{id}/lending')
def get_lending(req):
    return {'items': sorted(lending(req.hh).get(_person(req), {}).values(), key=lambda x: x['currency'])}


@route('PUT', '/api/people/{kind}/{id}/remind')
def set_remind(req):
    """A date to expect the open balance back (or to pay it): the look-ahead counts it in that month. on: null clears it."""
    key, b = _person(req), req.json
    k = remind_key(*key, valid.currency(b.get('currency')))
    if b.get('on'):
        req.hh.run('INSERT INTO settings (household_id, key, value) VALUES (:hid, :k, :v) ON CONFLICT (household_id, key) DO UPDATE SET value = :v',
                   k=k, v=valid.day(b['on'], 'on'))
    else:
        req.hh.run('DELETE FROM settings WHERE household_id = :hid AND key = :k', k=k)
    return get_lending(req)


# ---------- phones ----------

def device_view(d):
    return {k: d[k] for k in ('id', 'name', 'platform', 'member_id', 'created_at', 'last_seen')}


@route('GET', '/api/shared', auth='user')
def shared_with_me(req):
    """What other households recorded with me as their contact (linked through their contact invite link, never by an
    email nobody verified): the balance and the unsettled split lines, from my side. Read-only; each side settles in its own household."""
    items = []
    for c in req.db.run('SELECT c.id, c.household_id, h.name FROM contacts c JOIN households h ON h.id = c.household_id '
                        'WHERE c.linked_user_id = :u AND c.removed_at IS NULL', u=req.user['id']):
        hh = Scoped(req.db, c['household_id'])
        bal = balances(hh)[('contact', c['id'])]
        lines = hh.run('SELECT t.day, t.merchant, t.merchant_raw, t.direction, t.currency, s.share_minor FROM splits s JOIN transactions t ON t.id = s.txn_id '
                       'WHERE s.household_id = :hid AND t.household_id = :hid AND s.contact_id = :c AND s.settled_at IS NULL AND t.deleted_at IS NULL '
                       'ORDER BY t.day DESC', c=c['id'])
        from api import plan
        cut = {r['key']: r['value'] for r in hh.run("SELECT key, value FROM settings WHERE household_id = :hid AND key LIKE 'settled.contact.%'")}
        costs = [x for x in plan.shared_costs(hh) if x['key'] == ('contact', c['id'])
                 and after_settle(cut.get(settle_key('contact', c['id'], x['currency'])), x['day'], x['created_at'], _tz(hh))]
        items.append({'household': c['name'], 'you_owe': [valid.money(v, k) for k, v in sorted(bal.items()) if v > 0],
                      'owed_to_you': [valid.money(-v, k) for k, v in sorted(bal.items()) if v < 0],
                      'lines': [{'day': r['day'], 'what': r['merchant'] or r['merchant_raw'],
                                 'your_share': valid.money(r['share_minor'] if r['direction'] == 'debit' else -r['share_minor'], r['currency'])}
                                for r in lines] + [{'day': x['day'], 'what': x['what'], 'your_share': valid.money(x['minor'], x['currency'])}
                                                   for x in sorted(costs, key=lambda x: x['day'], reverse=True)]})
    return {'items': items}


SHORTCUT_FILE = 'ledger-sms.shortcut'  # no space: Vercel's function never served "Ledger SMS.shortcut"; app.py names the download


def shortcut_url():
    """The iOS Shortcut to install: SHORTCUT_URL (e.g. an iCloud link), else the signed file in web/public when it was built in."""
    return os.environ.get('SHORTCUT_URL', '') or ('/' + SHORTCUT_FILE if (DIST / SHORTCUT_FILE).is_file() else '')


SLOTS = Path(os.environ.get('SHORTCUT_SLOTS', '/var/lib/expense/shortcuts'))  # signed on a Mac: scripts/sign_shortcut.sh slots
TICKET_MINUTES = 15


def _ticket(db, member_id, issued=None):
    return auth.link_token(db, 'shortcut', f'{member_id}.{issued or int(time.time())}')


def install_url(req):
    """One tap installs a Shortcut with its key built in: a link to a signed slot, while the Mac-signed stock lasts.
    The link carries a short ticket, not the cookie: from the Home Screen app iOS opens it in a Safari sheet, which has
    its own cookies (and a Done button, unlike a download inside the app, which strands it)."""
    if req.member['role'] == 'viewer' or not any(SLOTS.glob('*.shortcut')):
        return ''
    return '/api/shortcut/' + _ticket(req.db, req.member['id'])


@route('GET', '/api/devices')
def list_devices(req):
    return {'items': [device_view(d) for d in req.hh.run('SELECT * FROM devices WHERE household_id = :hid AND revoked_at IS NULL ORDER BY created_at')],
            'shortcut_url': shortcut_url(), 'install_url': install_url(req)}


@route('GET', '/api/shortcut/{ticket}', auth='public')
def install_shortcut(req):
    """Claims one signed slot for the ticket's member: its key becomes a new iPhone device, its file is sent once and deleted."""
    t = req.params['ticket']
    parts = t.split('.')
    if len(parts) != 3 or not parts[1].isdigit() or not hmac.compare_digest(t, _ticket(req.db, parts[0], parts[1])):
        raise ApiError(404, 'this install link is not valid')
    issued = int(parts[1])
    if time.time() - issued > TICKET_MINUTES * 60:
        raise ApiError(410, 'this install link expired: go back to Ledger and tap Install again')
    m = req.db.one("SELECT * FROM members WHERE id = :id AND removed_at IS NULL AND role != 'viewer'", id=parts[0])
    if not m:
        raise ApiError(404, 'this install link is not valid')
    hh = Scoped(req.db, m['household_id'])
    since = datetime.fromtimestamp(issued, timezone.utc).isoformat(timespec='seconds')
    if hh.one('SELECT 1 FROM devices WHERE household_id = :hid AND member_id = :m AND created_at >= :t', m=m['id'], t=since):
        raise ApiError(410, 'this install link was used: go back to Ledger and tap Install again')  # one phone per ticket
    for f in sorted(SLOTS.glob('*.shortcut')):
        mine = f.with_suffix('.claimed')
        try:
            f.rename(mine)  # atomic: of two taps, only one gets this slot
        except OSError:
            continue
        sha_file = f.with_suffix('.sha')
        data, key_hash = mine.read_bytes(), sha_file.read_text().strip()
        hh.insert('devices', user_id=m['user_id'], member_id=m['id'], name='iPhone', platform='iphone',
                  key_hash=key_hash, created_at=now(), last_seen='')
        mine.unlink()
        sha_file.unlink()
        req.headers_out += [('Content-Disposition', 'attachment; filename="Ledger SMS.shortcut"'), ('Cache-Control', 'no-store')]
        return 200, data, 'application/octet-stream'
    raise ApiError(410, 'no ready-made Shortcut left: go back to Ledger and use Copy setup')


@route('POST', '/api/devices')
def add_device(req):
    b = req.json
    name, platform = valid.text(b.get('name'), 'name'), valid.choice(b.get('platform'), PLATFORMS, 'platform', 'other')
    key = secrets.token_urlsafe(32)
    d = req.hh.insert('devices', user_id=req.user['id'], member_id=req.member['id'], name=name, platform=platform,
                      key_hash=auth.sha(key), created_at=now(), last_seen='')
    url = auth.base_url(req) + '/api/ingest/sms/batch'  # phones post {messages: [...]} here with the key
    setup = json.dumps({'url': url, 'key': key})
    # iPhone: the app copies `setup` and opens shortcut_url; the Shortcut's import question takes the paste
    return 201, {'device': device_view(req.hh.get('devices', d['id'])), 'key': key, 'sms_url': url, 'setup': setup, 'shortcut_url': shortcut_url()}


@route('DELETE', '/api/devices/{id}')
def revoke_device(req):
    d = req.hh.one('SELECT * FROM devices WHERE id = :id AND household_id = :hid AND revoked_at IS NULL', id=valid.ident(req.params['id'], 'device'))
    if not d:
        raise ApiError(404, 'device not found')
    if d['user_id'] != req.user['id'] and req.member['role'] not in ('owner', 'admin'):
        raise ApiError(403, "only its owner or an admin can remove this phone")
    req.hh.update('devices', d['id'], revoked_at=now())
    return {'id': d['id'], 'deleted': True}
