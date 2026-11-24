"""Plan for v3: liabilities, commitments (bills, rent, subscriptions, EMIs) with sharers, sinking funds, assets
(property, vehicles, investments), company claims and settings. Numbers come from api/insights.load() + engine.py."""
import base64
import binascii
import json
import re
from collections import Counter, defaultdict
from datetime import date

import engine
from api import insights, valid
from api.app import ApiError, route
from api.db import now, per_request

M = engine.money
LIAB_KINDS = ('loan', 'credit_card', 'bnpl', 'person', 'other')
COMMIT_KINDS = ('rent', 'bill', 'subscription', 'emi', 'insurance', 'school', 'support', 'milestone', 'other')
ASSET_KINDS = ('property', 'vehicle', 'home', 'investment', 'gold', 'other')  # home: a rented home (no purchase, no verdict)
CLAIM_STATUS = ('draft', 'submitted', 'paid', 'partly', 'rejected')
REFS = {'account_id': 'accounts', 'contact_id': 'contacts', 'holder_contact_id': 'contacts', 'member_id': 'members', 'for_member_id': 'members',
        'liability_id': 'liabilities', 'asset_id': 'assets', 'paid_txn_id': 'transactions'}
SPECS = {
    'liabilities': ({'kind': LIAB_KINDS, 'name': 'text', 'lender': 'text', 'currency': 'cur', 'principal_minor': 'int',
                     'opening_balance_minor': 'int', 'as_of': 'day', 'rate_bp': 'int', 'emi_minor': 'int', 'due_day': 'int',
                     'start_on': 'day', 'end_on': 'day', 'emi_from': 'day', 'match_pattern': 'text', 'account_id': 'ref', 'contact_id': 'ref', 'member_id': 'ref',
                     'holder_contact_id': 'ref', 'my_share_pct': 'int', 'profit_method': ('reducing', 'flat')},
                    ('kind', 'name', 'currency')),
    'commitments': ({'name': 'text', 'kind': COMMIT_KINDS, 'amount_minor': 'int', 'currency': 'cur', 'cycle_months': (0, 1, 3, 6, 12),
                     'next_due': 'day', 'end_on': 'day', 'country': 'text', 'match_pattern': 'text', 'account_id': 'ref',
                     'liability_id': 'ref', 'asset_id': 'ref', 'for_member_id': 'ref'},
                    ('name', 'kind', 'amount_minor', 'currency', 'next_due')),
    'funds': ({'name': 'text', 'target_minor': 'int', 'currency': 'cur', 'due_on': 'day'}, ('name', 'target_minor', 'currency', 'due_on')),
    'assets': ({'kind': ASSET_KINDS, 'name': 'text', 'currency': 'cur', 'cost_minor': 'int', 'value_minor': 'int', 'value_as_of': 'day',
                'liability_id': 'ref', 'match_pattern': 'text', 'details': 'json'}, ('kind', 'name', 'currency')),
    'asset_milestones': ({'name': 'text', 'due_on': 'day', 'amount_minor': 'int', 'paid_txn_id': 'ref', 'paid_on': 'day',
                          'liability_id': 'ref', 'disbursed_on': 'day'},
                         ('name', 'due_on', 'amount_minor')),
    'trips': ({'name': 'text', 'city': 'text', 'country': 'text', 'start_on': 'day', 'end_on': 'day', 'kind': ('business', 'personal')},
              ('name', 'start_on', 'end_on')),
    'claims': ({'name': 'text', 'payer': 'text', 'status': CLAIM_STATUS, 'submitted_on': 'day', 'member_id': 'ref',
                'total_minor': 'int', 'total_currency': 'cur'}, ('name',)),
}


# ---------- validation ----------

def clean(hh, table, b, create):
    """The body's known fields, checked; on create the required ones must be there."""
    spec, required = SPECS[table]
    out = {}
    for k, kind in spec.items():
        if k not in b:
            if create and k in required:
                raise ApiError(400, f'{k} is required')
            continue
        v = b[k]
        if v is None or v == '':
            if k in required or kind in ('int', 'cur', 'json') or isinstance(kind, tuple):
                raise ApiError(400, f'{k} is required')
            out[k] = None if kind == 'ref' else ''
            continue
        if isinstance(kind, tuple):
            if v not in kind:
                raise ApiError(400, f'{k} must be one of {", ".join(map(str, kind))}')
        elif kind == 'text':
            if not isinstance(v, str) or len(v) > 200:
                raise ApiError(400, f'{k} must be text up to 200 characters')
            v = v.strip()
        elif kind == 'int':
            if not isinstance(v, int) or isinstance(v, bool) or abs(v) > 10 ** 15:
                raise ApiError(400, f'{k} must be a whole number')
        elif kind == 'cur':
            if not isinstance(v, str) or len(v) != 3 or not v.isalpha():
                raise ApiError(400, f'{k} must be a 3-letter currency code')
            v = v.upper()
        elif kind == 'day':
            try:
                date.fromisoformat(v)
            except (TypeError, ValueError):
                raise ApiError(400, f'{k} must be a date YYYY-MM-DD')
        elif kind == 'ref':
            if not isinstance(v, str) or not hh.get(REFS[k], v):
                raise ApiError(400, f'{k}: no such {REFS[k][:-1]} in this household')
        elif kind == 'json':
            if not isinstance(v, dict):
                raise ApiError(400, f'{k} must be an object')
            v = json.dumps(v)
        out[k] = v
    return out


def _get(hh, table, id, what):
    row = hh.get(table, id)
    if not row:
        raise ApiError(404, f'no such {what}')
    return row


def _txn(hh, id):
    if not isinstance(id, str) or not hh.one('SELECT id FROM transactions WHERE id = :id AND household_id = :hid AND deleted_at IS NULL', id=id):
        raise ApiError(400, f'no such transaction: {id}')
    return id


def set_meta(hh, txn_id, **cols):
    """Upsert a transaction's meaning (txn_meta has no id column, so not Scoped.insert/update)."""
    cols['updated_at'] = now()
    if hh.one('SELECT txn_id FROM txn_meta WHERE txn_id = :t AND household_id = :hid', t=txn_id):
        sets = ', '.join(f'{k} = :{k}' for k in cols)
        hh.run(f'UPDATE txn_meta SET {sets} WHERE txn_id = :t AND household_id = :hid', t=txn_id, **cols)
    else:
        cols = {'purpose': 'spend', 'confidence': 1.0, 'set_by': 'rule', **cols}
        names = ', '.join(cols)
        hh.run(f'INSERT INTO txn_meta (txn_id, household_id, {names}) VALUES (:t, :hid, {", ".join(":" + k for k in cols)})', t=txn_id, **cols)


def reclassify(hh, txn_ids=None, rule=None):
    """Let the classifier re-tag transactions after a rule-bearing change. rule=(table, id): only the transactions that
    rule's pattern could match or that are tagged to it, without transfer pairing (a rule never changes a pair)."""
    from api import classify
    if rule:
        return classify.reclassify(hh, classify.candidates(hh, *rule), pair=False)
    classify.reclassify(hh, txn_ids)


def deleted(id):
    return {'id': id, 'deleted': True}


def _people(hh):
    names = {m['id']: m['display_name'] for m in hh.run('SELECT id, display_name FROM members WHERE household_id = :hid')}
    names.update({c['id']: c['name'] for c in hh.run('SELECT id, name FROM contacts WHERE household_id = :hid')})
    return names


def txn_views(ctx, rows):
    """API Txn objects (the ledger's shape) for insights rows, which carry every column ledger.TXN_SELECT has."""
    from api import ledger
    return ledger.txn_views(ctx['hh'], rows)


# ---------- liabilities ----------

def liability_json(l, ctx):
    cur, out = l['currency'], l['outstanding_minor']
    payoff = None
    if out <= 0:
        payoff = (l['payments'][-1]['day'] if l['payments'] else ctx['today'])[:7]
    elif l['emi_minor'] and not l['closed_at']:
        d = insights.debt_of(ctx, l['id']) or {}
        months = engine.payoff([{'id': 1, 'kind': 'loan', 'balance': out, 'rate_bp': l['rate_bp'], 'emi': l['emi_minor'],
                                 'flat': d.get('interest_minor') if l.get('profit_method') == 'flat' else None}], 0)['debt_months']
        payoff = engine.add_months(ctx['today'][:7], months) if months is not None else None
    principal = l['principal_minor'] or l['opening_balance_minor']
    cons = l.get('construction')
    lent = cons['disbursed'] if cons else principal  # a construction loan has only lent what it disbursed
    return {'id': l['id'], 'kind': l['kind'], 'name': l['name'], 'lender': l['lender'], 'currency': cur, 'principal': M(principal, cur),
            'opening_balance': M(l['opening_balance_minor'], cur), 'as_of': l['as_of'], 'outstanding': M(out, cur), 'rate_bp': l['rate_bp'],
            'emi': M(l['emi_minor'], cur), 'due_day': l['due_day'], 'start_on': l['start_on'], 'end_on': l['end_on'],
            'paid_pct': round(100 * (lent - out) / lent) if lent else None, 'payoff_month': payoff, 'emi_from': l['emi_from'] or None,
            'construction': {**{k: M(cons[k], cur) for k in ('disbursed', 'undisbursed', 'pre_emi', 'monthly')}, 'sanctioned': M(principal, cur),
                             'phase': cons['phase'], 'emi_from': cons['emi_from'],
                             'tranches': [{**{k: t[k] for k in ('milestone_id', 'asset_id', 'name', 'day', 'future')}, 'amount': M(t['amount_minor'], cur)}
                                          for t in cons['tranches']]} if cons else None,
            'interest_month': M((insights.debt_of(ctx, l['id']) or {}).get('interest_minor', 0) if out > 0 else 0, cur), 'account_id': l['account_id'], 'contact_id': l['contact_id'],
            'member_id': l['member_id'], 'match_pattern': l['match_pattern'], 'closed': bool(l['closed_at']),
            'payments': [{'txn_id': p['txn_id'], 'day': p['day'], 'amount': M(p['amount'], cur), 'interest': M(p['interest'], cur),
                          'principal': M(p['amount'] - p['interest'], cur)} for p in l['payments']],
            'holder_contact_id': l.get('holder_contact_id'), 'my_share_pct': l.get('my_share_pct') or 100, 'shared': _shared_loan(l, ctx),
            'profit_method': l.get('profit_method') or 'reducing'}


def _shared_loan(l, ctx):
    """A loan in someone else's name (holder) that you share: the whole loan's numbers (the rest of the shape is your
    share) and whether this month's part was sent to the holder."""
    if not l.get('holder_contact_id') and (l.get('my_share_pct') or 100) == 100:
        return None
    cur, month = l['currency'], ctx['today'][:7]
    names = ctx.setdefault('names', _people(ctx['hh']))
    sent = [p for p in l['payments'] if p['day'][:7] == month]
    return {'holder': {'id': l['holder_contact_id'], 'name': names.get(l['holder_contact_id'], '')} if l.get('holder_contact_id') else None,
            'loan_principal': M(l['loan']['principal_minor'], cur), 'loan_opening_balance': M(l['loan']['opening_balance_minor'], cur),
            'loan_emi': M(l['loan']['emi_minor'], cur), 'sent_this_month': bool(sent), 'sent_txn_id': sent[-1]['txn_id'] if sent else None}


def _share_pct(cols):
    if 'my_share_pct' in cols and not 1 <= cols['my_share_pct'] <= 100:
        raise ApiError(400, 'my_share_pct must be 1-100')
    return cols


def _one_liability(req, id):
    ctx = insights.load(req)
    l = next((l for l in ctx['liabs'] if l['id'] == id), None)
    if not l:
        raise ApiError(404, 'no such liability')
    return liability_json(l, ctx)


@route('GET', '/api/liabilities')
def liabilities(req):
    ctx = insights.load(req)
    items = [liability_json(l, ctx) for l in ctx['liabs']]
    open_ = [l for l in ctx['liabs'] if not l['closed_at']]
    cur = ctx['cur']
    return {'items': items, 'emi_total': M(sum(insights.to_cur(l['emi_minor'], l['currency'], ctx) for l in open_ if l['outstanding_minor'] > 0), cur),
            'outstanding_total': M(sum(insights.to_cur(l['outstanding_minor'], l['currency'], ctx) for l in open_), cur)}


@route('GET', '/api/liabilities/{id}')
def liability(req):
    return _one_liability(req, req.params['id'])


@route('POST', '/api/liabilities')
def liability_add(req):
    cols = _share_pct(clean(req.hh, 'liabilities', req.json, True))
    cols.setdefault('opening_balance_minor', cols.get('principal_minor', 0))
    cols.setdefault('as_of', insights.today_in(None))
    row = req.hh.insert('liabilities', created_at=now(), **cols)
    reclassify(req.hh, rule=('liabilities', row['id']))
    return 201, _one_liability(req, row['id'])


@route('PATCH', '/api/liabilities/{id}')
def liability_edit(req):
    _get(req.hh, 'liabilities', req.params['id'], 'liability')
    cols = _share_pct(clean(req.hh, 'liabilities', req.json, False))
    if 'closed' in req.json:
        cols['closed_at'] = now() if req.json['closed'] else None
    req.hh.update('liabilities', req.params['id'], **cols)
    reclassify(req.hh, rule=('liabilities', req.params['id']))
    return _one_liability(req, req.params['id'])


@route('DELETE', '/api/liabilities/{id}')
def liability_delete(req):
    _get(req.hh, 'liabilities', req.params['id'], 'liability')
    req.hh.run('UPDATE txn_meta SET liability_id = NULL WHERE liability_id = :id AND household_id = :hid', id=req.params['id'])
    req.hh.run('DELETE FROM liabilities WHERE id = :id AND household_id = :hid', id=req.params['id'])
    return deleted(req.params['id'])


# ---------- commitments ----------

def commitment_json(c, ctx, names=None):
    st, cur, cycle = ctx['status'][c['id']], c['currency'], c['cycle_months']
    start = engine.add_months(st['next_due'], -max(1, cycle)) if cycle else '0000'
    pays = ctx['payments'][c['id']]
    names = names if names is not None else ctx.setdefault('names', {})

    def paid(s):
        if any((p['payer_member_id'], p['payer_contact_id']) == (s['member_id'], s['contact_id']) and p['paid_on'] >= start for p in pays):
            return True
        who = s['member_id'] or s['contact_id']
        return any(t['person_id'] == who and t['direction'] == 'credit' and t['day'] >= start and t['currency'] == cur
                   and t['amount_minor'] >= s['share_minor'] * 0.9 for t in ctx['raw_txns'])

    mine = [(t['day'], t['id']) for t in ctx['raw_txns'] if t['commitment_id'] == c['id'] and t['direction'] == 'debit']
    sharer_keys = {(s['member_id'], s['contact_id']) for s in ctx['shares'][c['id']]}
    mine += [(p['paid_on'], p['txn_id']) for p in pays if (p['payer_member_id'], p['payer_contact_id']) not in sharer_keys]
    last = max(mine, default=None)
    fund = next((f['id'] for f in ctx['funds'] if f['commitment_id'] == c['id']), None)
    return {'id': c['id'], 'name': c['name'], 'kind': c['kind'], 'amount': M(c['amount_minor'], cur), 'my_share': M(engine.your_share(c), cur),
            'cycle_months': cycle, 'next_due': st['next_due'], 'end_on': c['end_on'], 'country': c['country'], 'match_pattern': c['match_pattern'],
            'account_id': c['account_id'], 'liability_id': c['liability_id'], 'asset_id': c['asset_id'], 'for_member_id': c['for_member_id'],
            'shares': [{'member_id': s['member_id'], 'contact_id': s['contact_id'], 'name': names.get(s['member_id'] or s['contact_id'], ''),
                        'share': M(s['share_minor'], cur), 'paid_this_cycle': paid(s)} for s in ctx['shares'][c['id']]],
            'status': st['status'], 'last_paid': {'day': last[0], 'txn_id': last[1]} if last else None, 'fund_id': fund}


def _commit_ctx(req):
    ctx = insights.load(req)
    ctx['names'] = _people(req.hh)
    return ctx


def _one_commitment(req, id):
    ctx = _commit_ctx(req)
    c = next((c for c in ctx['commits'] if c['id'] == id), None)
    if not c:
        raise ApiError(404, 'no such commitment')
    return commitment_json(c, ctx)


def _save_shares(req, cid):
    items = req.json.get('shares')
    if items is None:
        return
    if not isinstance(items, list):
        raise ApiError(400, 'shares must be a list')
    rows = []
    for s in items:
        if not isinstance(s, dict) or not isinstance(s.get('share_minor'), int) or s['share_minor'] < 0:
            raise ApiError(400, 'each share needs member_id or contact_id and share_minor')
        refs = clean(req.hh, 'liabilities', {k: s[k] for k in ('member_id', 'contact_id') if s.get(k)}, False)
        if len(refs) != 1:
            raise ApiError(400, 'each share needs exactly one of member_id or contact_id')
        rows.append({'member_id': refs.get('member_id'), 'contact_id': refs.get('contact_id'), 'share_minor': s['share_minor']})
    req.hh.run('DELETE FROM commitment_shares WHERE commitment_id = :c AND household_id = :hid', c=cid)
    for r in rows:
        req.hh.insert('commitment_shares', commitment_id=cid, **r)


def _sync_fund(hh, cid):
    """A commitment paid every 3, 6 or 12 months gets a sinking fund: your share, by its next due date."""
    c = hh.get('commitments', cid)
    f = hh.one('SELECT id FROM funds WHERE household_id = :hid AND commitment_id = :c AND closed_at IS NULL', c=cid)
    if c and c['cycle_months'] > 1 and not c['ended_at']:
        mine = c['amount_minor'] - sum(s['share_minor'] for s in hh.run('SELECT share_minor FROM commitment_shares WHERE household_id = :hid AND commitment_id = :c', c=cid))
        cols = {'name': c['name'], 'target_minor': max(0, mine), 'currency': c['currency'], 'due_on': c['next_due']}
        if f:
            hh.update('funds', f['id'], **cols)
        else:
            hh.insert('funds', commitment_id=cid, created_at=now(), **cols)
    elif f:
        hh.update('funds', f['id'], closed_at=now())


@route('GET', '/api/commitments')
def commitments(req):
    ctx = _commit_ctx(req)
    items = [commitment_json(c, ctx) for c in ctx['commits']]
    monthly = sum(insights.to_cur(engine.your_share(c), c['currency'], ctx) / c['cycle_months'] for c in ctx['commits'] if c['cycle_months'])
    return {'items': items, 'monthly_total': M(monthly, ctx['cur'])}


@route('GET', '/api/commitments/detect')
def commitments_detect(req):
    ctx = insights.load(req)
    known = [(c['match_pattern'] or c['name']).strip().lower() for c in ctx['commits']]
    out = []
    for d in engine.detect_commitments(ctx['txns'], ctx['today'], known):
        out.append({'name': d['name'], 'kind': d['kind'], 'amount': d['amount'], 'cycle_months': d['cycle_months'], 'next_due': d['next_due'],
                    'end_on': '', 'country': '', 'match_pattern': d['match'], 'account_id': None, 'liability_id': None, 'asset_id': None,
                    'for_member_id': None, 'shares': [], 'evidence_txn_ids': d['evidence_txn_ids']})
    return {'items': out}


@route('GET', '/api/commitments/{id}')
def commitment(req):
    return _one_commitment(req, req.params['id'])


@route('POST', '/api/commitments')
def commitment_add(req):
    cols = clean(req.hh, 'commitments', req.json, True)
    evidence = req.json.get('evidence_txn_ids') or []  # a confirmed suggestion: the payments it was found in
    if not isinstance(evidence, list) or len(evidence) > 500:
        raise ApiError(400, 'evidence_txn_ids must be a list of transaction ids')
    evidence = [valid.ident(t, 'evidence_txn_ids') for t in evidence]
    with req.db.tx():
        row = req.hh.insert('commitments', created_at=now(), **cols)
        _save_shares(req, row['id'])
        _sync_fund(req.hh, row['id'])
        for t in evidence:  # import rows too: the loader's meaning stays, only the tie to the commitment is added
            req.hh.run('UPDATE txn_meta SET commitment_id = :c WHERE household_id = :hid AND txn_id = :t AND commitment_id IS NULL', c=row['id'], t=t)
    reclassify(req.hh, rule=('commitments', row['id']))
    return 201, _one_commitment(req, row['id'])


@route('PATCH', '/api/commitments/{id}')
def commitment_edit(req):
    cid = req.params['id']
    _get(req.hh, 'commitments', cid, 'commitment')
    cols = clean(req.hh, 'commitments', req.json, False)
    with req.db.tx():
        req.hh.update('commitments', cid, **cols)
        _save_shares(req, cid)
        _sync_fund(req.hh, cid)
    reclassify(req.hh, rule=('commitments', cid))
    return _one_commitment(req, cid)


@route('DELETE', '/api/commitments/{id}')
def commitment_delete(req):
    cid = req.params['id']
    _get(req.hh, 'commitments', cid, 'commitment')
    req.hh.update('commitments', cid, ended_at=now())
    _sync_fund(req.hh, cid)
    return deleted(cid)


@route('POST', '/api/commitments/{id}/paid')
def commitment_paid(req):
    """Mark this cycle paid: by me (optionally with the payment's transaction) or by a sharer."""
    cid, b = req.params['id'], req.json
    c = _get(req.hh, 'commitments', cid, 'commitment')
    ctx = insights.load(req)
    if cid not in ctx['status']:
        raise ApiError(409, 'this commitment has ended')
    due = ctx['status'][cid]['next_due']
    payer, member_id, contact_id, share = b.get('payer') or {}, None, None, None
    if payer:
        if payer.get('kind') not in ('member', 'contact') or not isinstance(payer.get('id'), str):
            raise ApiError(400, 'payer must be {kind: member|contact, id}')
        key = payer['kind'] + '_id'
        share = next((s for s in ctx['shares'][cid] if s[key] == payer['id']), None)
        member_id, contact_id = (payer['id'], None) if key == 'member_id' else (None, payer['id'])
        if not share and contact_id:
            raise ApiError(400, 'that contact does not share this commitment')
        if not share:
            _get(req.hh, 'members', member_id, 'member')  # another member paid the whole of it
    amount = b.get('amount_minor')
    if amount is not None and (not isinstance(amount, int) or amount <= 0):
        raise ApiError(400, 'amount_minor must be a whole number above 0')
    txn_id = _txn(req.hh, b['txn_id']) if b.get('txn_id') else None
    if txn_id and not share:
        set_meta(req.hh, txn_id, commitment_id=cid)
    req.hh.insert('commitment_payments', commitment_id=cid, cycle_due=due, txn_id=txn_id, payer_member_id=member_id,
                  payer_contact_id=contact_id, amount_minor=amount or (share['share_minor'] if share else c['amount_minor']),
                  paid_on=insights.today_in(ctx['house'].get('timezone')))
    return _one_commitment(req, cid)


# ---------- funds ----------

def fund_json(f, ctx, pot=None):
    cur, now_ = f['currency'], ctx['today']
    monthly = engine.fund_projection(f, now_[:7], 1)[0]
    left = engine.months_between(now_, f['due'])
    if f['cycle_months'] > 1:  # where a commitment's fund should be by now
        on_track = f['saved_minor'] >= f['target_minor'] * (f['cycle_months'] - max(0, left) - 1) / f['cycle_months']
    else:
        on_track = f['saved_minor'] >= f['target_minor'] or f['saved_minor'] >= f['target_minor'] - monthly * (max(0, left) + 1) - 1
    return {'id': f['id'], 'name': f['name'], 'target': M(f['target_minor'], cur), 'due_on': f['due'], 'saved': M(f['saved_minor'], cur),
            'monthly': M(monthly, cur), 'on_track': bool(on_track), 'commitment_id': f['commitment_id'],
            'pot': pot_json(pot, _people(ctx['hh'])) if pot else None, **({'saved': M(pot['calc']['balance'], cur)} if pot else {})}


def _one_fund(req, id):
    ctx = insights.load(req)
    f = next((f for f in ctx['funds'] if f['id'] == id), None)
    if not f:
        raise ApiError(404, 'no such fund')
    return fund_json(f, ctx, next((p for p in pots(req.hh, ctx['today']) if p['fund']['id'] == id), None))


@route('GET', '/api/funds')
def funds(req):
    ctx = insights.load(req)
    by_id = {p['fund']['id']: p for p in pots(req.hh, ctx['today'])}
    items = [fund_json(f, ctx, by_id.get(f['id'])) for f in ctx['funds']]
    return {'items': items, 'monthly_total': M(sum(insights.to_cur(f['monthly']['minor'], f['monthly']['currency'], ctx) for f in items), ctx['cur'])}


@route('GET', '/api/funds/{id}')
def fund(req):
    return _one_fund(req, req.params['id'])


@route('POST', '/api/funds')
def fund_add(req):
    b = req.json
    if isinstance(b.get('rent'), dict):  # a pot has no target or due date of its own
        b = {'target_minor': 0, 'due_on': b['rent'].get('from'), **b}
    with req.db.tx():
        row = req.hh.insert('funds', created_at=now(), **clean(req.hh, 'funds', b, True))
        if 'rent' in b:
            _save_rent(req, row['id'], b['rent'])
    if 'rent' in b:
        reclassify(req.hh, rule=('funds', row['id']))  # past rent credits that match get tagged to the pot
    return 201, _one_fund(req, row['id'])


@route('PATCH', '/api/funds/{id}')
def fund_edit(req):
    _get(req.hh, 'funds', req.params['id'], 'fund')
    with req.db.tx():
        req.hh.update('funds', req.params['id'], **clean(req.hh, 'funds', req.json, False))
        if 'rent' in req.json:
            _save_rent(req, req.params['id'], req.json['rent'])
    if 'rent' in req.json:
        reclassify(req.hh, rule=('funds', req.params['id']))
    return _one_fund(req, req.params['id'])


@route('DELETE', '/api/funds/{id}')
def fund_delete(req):
    _get(req.hh, 'funds', req.params['id'], 'fund')
    req.hh.update('funds', req.params['id'], closed_at=now())
    return deleted(req.params['id'])


@route('POST', '/api/funds/{id}/move')
def fund_move(req):
    """Put money in (positive) or take it out (negative)."""
    _get(req.hh, 'funds', req.params['id'], 'fund')
    amount, b = req.json.get('amount_minor'), req.json
    if not isinstance(amount, int) or isinstance(amount, bool) or not amount:
        raise ApiError(400, 'amount_minor must be a whole number, not 0')
    txn_id = _txn(req.hh, b['txn_id']) if b.get('txn_id') else None
    day = clean(req.hh, 'funds', {'due_on': b['on_day']}, False)['due_on'] if b.get('on_day') else None
    ctx_day = insights.today_in((req.db.one('SELECT timezone FROM households WHERE id = :id', id=req.hh.hid) or {}).get('timezone'))
    req.hh.insert('fund_moves', fund_id=req.params['id'], on_day=day or ctx_day, amount_minor=amount, txn_id=txn_id)
    return _one_fund(req, req.params['id'])


# ---------- rent pots: a fund fed by a tenant's rent and shared with co-owners (docs/brain/api-v3.md, "Rent pots") ----------

def _save_rent(req, fid, r):
    """Set a fund's rent arrangement: {tenant: {contact_id} | {name, email?, phone?}, amount_minor, from, match_pattern?,
    shares: [{member_id | contact_id, share_pct}]} (shares are the co-owners besides the household)."""
    from api import households
    if not isinstance(r, dict):
        raise ApiError(400, 'rent must be an object')
    t, amount = r.get('tenant'), r.get('amount_minor')
    if not isinstance(t, dict):
        raise ApiError(400, 'rent.tenant must be {contact_id} or {name, email}')
    if not isinstance(amount, int) or isinstance(amount, bool) or not 0 < amount <= 10 ** 12:
        raise ApiError(400, 'rent.amount_minor must be a whole number above 0')
    if not r.get('from'):
        raise ApiError(400, 'rent.from is required')
    start = clean(req.hh, 'funds', {'due_on': r['from']}, False)['due_on']
    if t.get('contact_id'):
        tenant = households._contact(req, t['contact_id'])
    else:
        tenant = req.hh.insert('contacts', created_at=now(), **{'email': '', 'phone': '', **households._contact_fields(t)})
    pattern = clean(req.hh, 'commitments', {'match_pattern': r.get('match_pattern') or tenant['name']}, False)['match_pattern']
    shares = r.get('shares') or []
    if not isinstance(shares, list) or len(shares) > 10:
        raise ApiError(400, 'rent.shares must be a list')
    rows = []
    for s in shares:
        pct = s.get('share_pct') if isinstance(s, dict) else None
        if not isinstance(pct, int) or isinstance(pct, bool) or not 0 < pct < 100 or bool(s.get('member_id')) == bool(s.get('contact_id')):
            raise ApiError(400, 'each share needs member_id or contact_id and share_pct 1-99')
        rows.append({'member_id': households._member(req, s['member_id'])['id'] if s.get('member_id') else None,
                     'contact_id': households._contact(req, s['contact_id'])['id'] if s.get('contact_id') else None, 'share_pct': pct})
    if sum(x['share_pct'] for x in rows) >= 100:
        raise ApiError(400, 'the co-owners\' shares must leave the household a part')
    if any(x['contact_id'] == tenant['id'] for x in rows):
        raise ApiError(400, 'the tenant cannot also own the rent')
    req.hh.update('funds', fid, tenant_contact_id=tenant['id'], rent_minor=amount, rent_from=start, match_pattern=pattern)
    req.hh.run('DELETE FROM fund_shares WHERE household_id = :hid AND fund_id = :f', f=fid)
    for x in rows:
        req.hh.insert('fund_shares', fund_id=fid, **x)


def _rent_months(f, today):
    """Months rent was due, from rent_from up to today (a month is due once its day of the month has come)."""
    out, m, dd = [], f['rent_from'][:7], f['rent_from'][8:10]
    while f['rent_from'] and f'{m}-{dd}' <= today and len(out) < 600:
        out.append(m)
        m = engine.add_months(m, 1)
    return out


def pot_key(fid, pid):
    return f'settled.pot.{fid}.{pid}'


def pots(hh, today):
    """Every open pot: {fund, shares, waived, calc (engine.pot), owes {person id: + they owe the household, - it owes them,
    since the last settle-up with them}}."""
    funds = hh.run('SELECT * FROM funds WHERE household_id = :hid AND closed_at IS NULL AND tenant_contact_id IS NOT NULL ORDER BY created_at, id')
    if not funds:
        return []
    shares, lines, waived = defaultdict(list), defaultdict(list), defaultdict(set)
    for s in hh.run('SELECT * FROM fund_shares WHERE household_id = :hid ORDER BY id'):
        shares[s['fund_id']].append(s)
    for m in hh.run('SELECT fund_id, on_day, amount_minor FROM fund_moves WHERE household_id = :hid AND txn_id IS NULL'):
        lines[m['fund_id']].append((m['on_day'], m['amount_minor']))
    for t in hh.run("SELECT m.fund_id, t.day, t.amount_minor, t.direction FROM txn_meta m JOIN transactions t ON t.id = m.txn_id "
                    "JOIN funds f ON f.id = m.fund_id AND f.household_id = m.household_id "
                    "WHERE m.household_id = :hid AND t.household_id = :hid AND t.deleted_at IS NULL AND t.currency = f.currency"):
        lines[t['fund_id']].append((t['day'], t['amount_minor'] if t['direction'] == 'credit' else -t['amount_minor']))
    for w in hh.run('SELECT fund_id, month FROM fund_waivers WHERE household_id = :hid'):
        waived[w['fund_id']].add(w['month'])
    snaps = {r['key']: int(r['value']) for r in hh.run("SELECT key, value FROM settings WHERE household_id = :hid AND key LIKE 'settled.pot.%'")}
    out = []
    for f in funds:
        pct = {s['member_id'] or s['contact_id']: s['share_pct'] for s in shares[f['id']]}
        calc = engine.pot(lines[f['id']], pct, [m for m in _rent_months(f, today) if m not in waived[f['id']]])
        out.append({'fund': f, 'shares': shares[f['id']], 'waived': sorted(waived[f['id']]), 'calc': calc,
                    'owes': {p: v - snaps.get(pot_key(f['id'], p), 0) for p, v in calc['owed'].items()}})
    return out


def pot_json(p, names):
    f, c, cur = p['fund'], p['calc'], p['fund']['currency']
    others = sum(s['share_pct'] for s in p['shares'])
    return {'tenant': {'id': f['tenant_contact_id'], 'name': names.get(f['tenant_contact_id'], '')}, 'rent': M(f['rent_minor'], cur),
            'rent_from': f['rent_from'], 'match_pattern': f['match_pattern'],
            'received': M(c['in'], cur), 'spent': M(c['out'], cur), 'balance': M(c['balance'], cur), 'from_pocket': M(c['short'], cur),
            'mine': {'share_pct': 100 - others, 'part': M(c['my_part'], cur)},
            'shares': [{'member_id': s['member_id'], 'contact_id': s['contact_id'], 'name': names.get(s['member_id'] or s['contact_id'], ''),
                        'share_pct': s['share_pct'], 'part': M(c['parts'][s['member_id'] or s['contact_id']], cur),
                        'owes_you': M(p['owes'][s['member_id'] or s['contact_id']], cur)} for s in p['shares']],
            'pending_months': c['missing'], 'rent_due': M(len(c['missing']) * f['rent_minor'], cur), 'waived_months': p['waived']}


@route('POST', '/api/funds/{id}/months')
def pot_month(req):
    """Mark a month of rent: received (credited to the pot without a bank line), waived, or due again (undoes both)."""
    f = _get(req.hh, 'funds', req.params['id'], 'fund')
    if not f['tenant_contact_id']:
        raise ApiError(400, 'this fund has no rent arrangement')
    b = req.json
    month, status = b.get('month'), b.get('status')
    if not isinstance(month, str) or not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', month):
        raise ApiError(400, 'month must be YYYY-MM')
    if status not in ('received', 'waived', 'due'):
        raise ApiError(400, 'status must be one of received, waived, due')
    day = engine.add_months(f['rent_from'], engine.months_between(f['rent_from'], month))
    with req.db.tx():
        req.hh.run('DELETE FROM fund_waivers WHERE household_id = :hid AND fund_id = :f AND month = :m', f=f['id'], m=month)
        req.hh.run('DELETE FROM fund_moves WHERE household_id = :hid AND fund_id = :f AND txn_id IS NULL AND on_day = :d AND amount_minor = :a',
                   f=f['id'], d=day, a=f['rent_minor'])  # a month marked received before
        if status == 'waived':
            req.db.run('INSERT INTO fund_waivers (household_id, fund_id, month) VALUES (:h, :f, :m)', h=req.hh.hid, f=f['id'], m=month)
        elif status == 'received':
            req.hh.insert('fund_moves', fund_id=f['id'], on_day=day, amount_minor=f['rent_minor'], txn_id=None)
    return _one_fund(req, f['id'])


# ---------- assets ----------

HOME_AUTO_TAG = {'currency': 'SAR', 'country': 'SA', 'categories': {'Rent & EMI': 'rent', 'Bills & Utilities': 'utilities',
                                                                     'Telecom & Internet': 'internet', 'Groceries': 'groceries'}}


@per_request
def asset_cost_rows(hh):
    """Every asset cost: the ones tagged by hand (asset_costs), plus spending a rented home's auto-tag rule picks up
    (details.auto_tag: {currency, country, categories: {category: cost_type | {cost_type, from?}}, from?}; a category's
    own from wins over the rule's), marked auto. A cost tagged by
    hand wins; spending from a rent pot is the pot's, never auto-tagged."""
    rows = [dict(c) for c in hh.run('SELECT * FROM asset_costs WHERE household_id = :hid')]
    rules = [(a['id'], json.loads(a['details'] or '{}').get('auto_tag'))
             for a in hh.run("SELECT id, details FROM assets WHERE household_id = :hid AND sold_at IS NULL AND kind = 'home' ORDER BY created_at, id")]
    rules = [(aid, r) for aid, r in rules if r and r.get('categories')]
    if not rules:
        return rows
    tagged = {c['txn_id'] for c in rows}
    for t in hh.run("SELECT t.id, t.day, t.category, t.currency, a.country, m.purpose, m.fund_id FROM transactions t "
                    "LEFT JOIN accounts a ON a.id = t.account_id AND a.household_id = t.household_id "
                    "LEFT JOIN txn_meta m ON m.txn_id = t.id AND m.household_id = t.household_id "
                    "WHERE t.household_id = :hid AND t.deleted_at IS NULL AND t.direction = 'debit'"):
        if t['id'] in tagged or t['fund_id'] or (t['purpose'] or 'spend') != 'spend':
            continue
        for aid, r in rules:
            kind = r['categories'].get(t['category'])
            start = r.get('from')
            if isinstance(kind, dict):  # e.g. the maid only from August: {cost_type: 'shared', from: '2026-08-01'}
                kind, start = kind['cost_type'], kind.get('from') or start
            if kind and t['currency'] == r.get('currency', t['currency']) and (not r.get('country') or t['country'] == r['country']) \
                    and t['day'] >= (start or ''):
                rows.append({'id': 'auto:' + t['id'], 'asset_id': aid, 'txn_id': t['id'], 'cost_type': kind, 'auto': True})
                break
    return rows


@per_request
def borrowed(hh):
    """{txn id: account_borrowers row} for plain spending on a lent card inside a saved range (POST /accounts/{id}/used-by)
    that the user hasn't set themselves and that isn't split. Fees, interest and card charges are purpose fee, so they stay yours."""
    out = {}
    for r in hh.run("SELECT b.*, t.id AS txn_id, t.day, t.created_at AS txn_created_at, t.amount_minor, t.currency FROM account_borrowers b "
                    "JOIN transactions t ON t.account_id = b.account_id AND t.household_id = b.household_id "
                    "LEFT JOIN txn_meta m ON m.txn_id = t.id AND m.household_id = t.household_id "
                    "WHERE b.household_id = :hid AND t.deleted_at IS NULL AND t.direction = 'debit' AND t.day >= b.from_day AND t.day <= b.to_day "
                    "AND (m.txn_id IS NULL OR (m.set_by != 'user' AND m.purpose = 'spend')) "
                    "AND t.id NOT IN (SELECT txn_id FROM splits WHERE household_id = :hid) ORDER BY b.created_at"):  # splits already say who owes
        out.setdefault(r['txn_id'], r)
    return out


@per_request
def shared_costs(hh):
    """What sharers owe the household for shared costs it paid (+), or it owes them for ones they paid (-):
    [{key: (member|contact, id), currency, minor, day, created_at, what}]. Each asset sharer's % of a tagged cost (a cost a
    sharer paid for you, purpose borrow, gives them back everyone's parts but yours), and each commitment sharer's share of
    every payment since the commitment was added, less what they marked paid. A split transaction (the splits say who
    owes), one in a rent pot (the pot splits it) and an asset cost of a commitment that has sharers are left out here."""
    txns = {t['id']: t for t in hh.run(
        "SELECT t.id, t.day, t.created_at, t.amount_minor, t.currency, t.direction, t.merchant, m.purpose, m.person_member_id, m.person_contact_id, "
        "m.fund_id, m.commitment_id FROM transactions t LEFT JOIN txn_meta m ON m.txn_id = t.id AND m.household_id = t.household_id "
        "WHERE t.household_id = :hid AND t.deleted_at IS NULL")}
    split = {s['txn_id'] for s in hh.run('SELECT txn_id FROM splits WHERE household_id = :hid')}
    pot = {f['id'] for f in hh.run('SELECT id FROM funds WHERE household_id = :hid AND tenant_contact_id IS NOT NULL')}
    key = lambda s: ('member', s['member_id']) if s['member_id'] else ('contact', s['contact_id'])
    skip = lambda t: t['id'] in split or t['fund_id'] in pot
    shares = defaultdict(list)
    for s in hh.run('SELECT * FROM commitment_shares WHERE household_id = :hid ORDER BY id'):
        shares[s['commitment_id']].append(s)
    out = []
    line = lambda k, cur, minor, day, created, what: out.append({'key': k, 'currency': cur, 'minor': round(minor), 'day': day, 'created_at': created, 'what': what})
    sharers = defaultdict(list)
    for s in hh.run('SELECT * FROM asset_sharers WHERE household_id = :hid'):
        sharers[s['asset_id']].append(s)
    for c in asset_cost_rows(hh):
        t = txns.get(c['txn_id'])
        ss = [s for s in sharers[c['asset_id']] if s['cost_type'] in (c['cost_type'], '*')]
        if not t or not ss or skip(t) or shares.get(t['commitment_id']):
            continue
        v = t['amount_minor'] * (1 if t['direction'] == 'debit' else -1)
        payer = (t['person_member_id'] or t['person_contact_id']) if t['purpose'] == 'borrow' else None
        what = f"{t['merchant']} ({c['cost_type']})"
        if payer:
            pk = ('member', payer) if t['person_member_id'] else ('contact', payer)
            line(pk, t['currency'], v * min(100, sum(s['share_pct'] for s in ss)) / 100, t['day'], t['created_at'], what)
        else:
            for s in ss:
                line(key(s), t['currency'], v * s['share_pct'] / 100, t['day'], t['created_at'], what)
    pays = defaultdict(list)
    for p in hh.run('SELECT * FROM commitment_payments WHERE household_id = :hid'):
        pays[p['commitment_id']].append(p)
    for c in hh.run('SELECT * FROM commitments WHERE household_id = :hid'):
        if not shares[c['id']]:
            continue
        keys = {(s['member_id'], s['contact_id']) for s in shares[c['id']]}
        since = (c['created_at'] or '')[:10]
        mine = [(t['day'], t['created_at']) for t in txns.values() if t['commitment_id'] == c['id'] and t['direction'] == 'debit'
                and t['currency'] == c['currency'] and t['day'] >= since and not skip(t)]
        mine += [(p['paid_on'], p['paid_on']) for p in pays[c['id']] if not p['txn_id'] and (p['payer_member_id'], p['payer_contact_id']) not in keys]
        for day, created in mine:
            for s in shares[c['id']]:
                line(key(s), c['currency'], s['share_minor'], day, created, c['name'])
        for p in pays[c['id']]:
            if (p['payer_member_id'], p['payer_contact_id']) in keys and (txns.get(p['txn_id']) or {}).get('purpose') not in ('repaid', 'repay'):
                line(('member', p['payer_member_id']) if p['payer_member_id'] else ('contact', p['payer_contact_id']), c['currency'],
                     -p['amount_minor'], p['paid_on'], p['paid_on'], f"{c['name']} (paid)")
    return out


def asset_json(a, ctx, names):
    hh_cur, cur, r = ctx['cur'], a['currency'], ctx['r']
    conv = lambda minor, c: engine.conv(minor, c, cur, r)
    stones = [m for m in ctx['milestones'] if m['asset_id'] == a['id']]
    details = json.loads(a['details'] or '{}')
    counted = {t['id'] for t in ctx['raw_txns'] if t['asset_id'] == a['id'] and t['direction'] == 'debit'}
    counted |= {m['paid_txn_id'] for m in stones if m['paid_txn_id'] and m['paid_txn_id'] in ctx['by_id']}
    paid = (details.get('paid_cash_minor') or 0) + sum(conv(ctx['by_id'][i]['amount_minor'], ctx['by_id'][i]['currency']) for i in counted)
    paid += sum(m['amount_minor'] for m in stones if m['paid_on'] and not m['paid_txn_id'])
    loan = next((l for l in ctx['liabs'] if l['id'] == a['liability_id']), None)
    financed = conv(loan['principal_minor'] or loan['opening_balance_minor'], loan['currency']) if loan else 0
    emi = conv(loan['emi_minor'], loan['currency']) if loan and loan['outstanding_minor'] > 0 and not loan['closed_at'] else 0
    months = {engine.add_months(ctx['today'][:7], -k) for k in (1, 2, 3)}  # running costs: average of the last 3 full months
    by_type = defaultdict(float)
    for c in ctx['costs']:
        t = ctx['by_id'].get(c['txn_id'])
        if c['asset_id'] == a['id'] and t and t['day'][:7] in months and t['direction'] == 'debit':
            by_type[c['cost_type']] += conv(t['amount_minor'], t['currency']) / 3
    sharers = ctx['asset_sharers'][a['id']]
    pct = lambda k: min(100, sum(s['share_pct'] for s in sharers if s['cost_type'] in (k, '*')))
    mine = sum(v * (100 - pct(k)) / 100 for k, v in by_type.items())
    unpaid = [m for m in stones if not (m['paid_on'] or m['paid_txn_id'] or m['disbursed_on'])]
    nxt = unpaid[0] if unpaid else None
    ms = lambda m: {'id': m['id'], 'name': m['name'], 'due_on': m['due_on'], 'amount': M(m['amount_minor'], cur),
                    'paid': bool(m['paid_on'] or m['paid_txn_id'] or m['disbursed_on']), 'paid_on': m['paid_on'], 'paid_txn_id': m['paid_txn_id'],
                    'liability_id': m['liability_id'], 'disbursed_on': m['disbursed_on']}
    pot = next((p for p in pots(ctx['hh'], ctx['today']) if p['fund']['id'] == details.get('fund_id')), None) if a['kind'] == 'home' else None
    cost_rows = [(c, ctx['by_id'][c['txn_id']]) for c in ctx['costs'] if c['asset_id'] == a['id'] and c['txn_id'] in ctx['by_id']]
    if pot:  # the home's groceries and the like, paid from its rent pot (split by the pot, not by the sharers here)
        cost_rows += [({'cost_type': 'groceries', 'pot': True}, ctx['by_id'][t['id']]) for t in ctx['raw_txns']
                      if t['id'] in ctx['by_id'] and ctx['by_id'][t['id']]['fund_id'] == pot['fund']['id'] and t['direction'] == 'debit']
    cost_rows.sort(key=lambda ct: ct[1]['day'], reverse=True)
    split_of = defaultdict(dict)
    for s in ctx['splits']:
        split_of[s['txn_id']][s['member_id'] or s['contact_id']] = s['share_minor']
    totals, parts, net, months_ = defaultdict(float), {}, defaultdict(float), defaultdict(lambda: [0.0, 0.0])
    for c, t in cost_rows:  # all-time cost per type; each sharer's part; what each owes you net (+) or you owe them (-)
        v = conv(t['amount_minor'], t['currency']) * (1 if t['direction'] == 'debit' else -1)
        totals[c['cost_type']] += v
        payer = (t['person_member_id'] or t['person_contact_id']) if t['purpose'] == 'borrow' else None
        ss = [] if c.get('pot') else [s for s in sharers if s['cost_type'] in (c['cost_type'], '*')]
        theirs = 0
        for s in ss:
            k = s['member_id'] or s['contact_id']
            part = conv(split_of[t['id']][k], t['currency']) if t['id'] in split_of and k in split_of[t['id']] else v * s['share_pct'] / 100
            parts.setdefault(k, [s, 0])[1] += part
            theirs += part
            if not payer:
                net[k] += part
        if payer and ss:
            net[payer] -= v - min(v, theirs)
        months_[t['day'][:7]][0] += v
        months_[t['day'][:7]][1] += v - theirs
    return {'id': a['id'], 'kind': a['kind'], 'name': a['name'], 'currency': cur, 'cost': M(a['cost_minor'], cur),
            'value_as_of': a['value_as_of'], 'paid': M(paid, cur), 'financed': M(financed, cur),
            'remaining': M(max(0, a['cost_minor'] - paid - financed), cur), 'milestones': [ms(m) for m in stones],
            'next_milestone': ms(nxt) if nxt else None, 'monthly_cost': M(sum(by_type.values()) + emi, cur), 'my_monthly_cost': M(mine + emi, cur),
            'costs_by_type': {k: M(v, cur) for k, v in sorted(by_type.items())},
            'sharers': [{'id': s['id'], 'cost_type': s['cost_type'], 'member_id': s['member_id'], 'contact_id': s['contact_id'],
                         'name': names.get(s['member_id'] or s['contact_id'], ''), 'share_pct': s['share_pct']} for s in sharers],
            'costs': [{'txn_id': t['id'], 'day': t['day'], 'merchant': t['merchant'], 'cost_type': c['cost_type'],
                       'amount': M(conv(t['amount_minor'], t['currency']), cur), 'auto': bool(c.get('auto')), 'from_pot': bool(c.get('pot')),
                       'paid_by': names.get(t['person_member_id'] or t['person_contact_id'], '') if t['purpose'] == 'borrow' else None}
                      for c, t in cost_rows],
            'cost_by_month': [{'month': m, 'total': M(v[0], cur), 'mine': M(v[1], cur)} for m, v in sorted(months_.items())[-12:]],
            'cost_totals': {k: M(v, cur) for k, v in sorted(totals.items())}, 'cost_total': M(sum(totals.values()), cur),
            'sharer_totals': [{'member_id': s['member_id'], 'contact_id': s['contact_id'], 'name': names.get(k, ''), 'amount': M(v, cur),
                               'net_owes_you': M(net[k], cur)} for k, (s, v) in parts.items()],
            'my_cost_total': M(sum(totals.values()) - sum(v for _, v in parts.values()), cur),
            'liability_id': a['liability_id'], 'match_pattern': a['match_pattern'], 'details': details,
            **(_home(a, ctx, names, pot) if a['kind'] == 'home' else
               _asset_worth(a, ctx, details, stones, counted, loan, conv, sum(totals.values()) - sum(v for _, v in parts.values())))}


def _home(a, ctx, names, pot):
    """A rented home: its rent (commitments linked to it, with their schedule), the tenant's rent and pending months from
    its rent pot (details.fund_id), and the auto-tag rule. No purchase, value or verdict."""
    return {'value': M(0, a['currency']), 'status': 'owned', 'verdict': None, 'valuation': None, 'funding': None,
            'rent': [commitment_json(c, ctx, names) for c in ctx['commits'] if c['asset_id'] == a['id']],
            'pot': {'fund_id': pot['fund']['id'], 'name': pot['fund']['name'], **pot_json(pot, names)} if pot else None,
            'auto_tag': json.loads(a['details'] or '{}').get('auto_tag')}


def _asset_worth(a, ctx, details, stones, counted, loan, conv, my_running):
    """Funding (own money by source, loan, interest), today's value (sold/written off, market value, depreciation or the
    recorded one) and the "was it a good buy" verdict (engine.asset_verdict)."""
    cur, today = a['currency'], ctx['today']
    bought = details.get('bought_on') or a['value_as_of'] or (a['created_at'] or today)[:10]
    own, sources = [], defaultdict(float)  # own money: (day, minor), and how much came from each account
    for i in counted:
        t = ctx['by_id'][i]
        own.append((t['day'], conv(t['amount_minor'], t['currency'])))
        sources[t['account_name'] or 'Other account'] += own[-1][1]
    for m in stones:
        if m['paid_on'] and not m['paid_txn_id']:
            own.append((m['paid_on'], m['amount_minor']))
            sources['Cash or not linked to a payment'] += m['amount_minor']
    if details.get('paid_cash_minor'):
        own.append((bought, details['paid_cash_minor']))
        sources['Cash or not linked to a payment'] += details['paid_cash_minor']
    lent = [(m['disbursed_on'], m['amount_minor']) for m in stones if m['disbursed_on'] and m['disbursed_on'] <= today]
    if loan and not lent:  # a loan that paid for it in one go (a car loan): up to what you did not pay yourself
        principal = conv(loan['principal_minor'] or loan['opening_balance_minor'], loan['currency'])
        lent = [(loan['start_on'] or bought, min(principal, max(0, a['cost_minor'] - sum(v for _, v in own))) if a['cost_minor'] else principal)]
    interest = [(p['day'], conv(p['interest'], loan['currency'])) for p in (loan['payments'] if loan else []) if p['interest']]
    flows = own + lent + interest
    if not any(v for _, v in own + lent) and a['cost_minor']:  # nothing recorded: the price, on the day it was bought
        flows = [(bought, a['cost_minor'])] + interest
    disposal, mv = details.get('disposal') or None, details.get('market_value') or None
    dep = details.get('depreciation_pct', 15)
    if disposal:
        value, day, basis, note = disposal['proceeds_minor'], disposal['on'], disposal['status'], disposal.get('note') or ''
    elif mv:
        value, day, basis, note = mv['minor'], mv.get('as_of') or today, 'market', mv.get('source') or ''
    elif a['kind'] == 'vehicle':
        value, day, basis, note = engine.depreciated(a['cost_minor'], bought, today, dep), today, 'depreciation', f'{dep:g}% a year since {bought}'
    else:
        value, day, basis, note = a['value_minor'] or a['cost_minor'], a['value_as_of'] or today, 'recorded' if a['value_minor'] else 'cost', ''
    cons = (loan or {}).get('construction')
    building = a['kind'] == 'property' and (any(not (m['paid_on'] or m['paid_txn_id'] or m['disbursed_on']) for m in stones)
                                            or bool(cons and cons['phase'] == 'pre_emi'))
    rates = ctx['settings']['fd_rates_bp'] or {}
    v = engine.asset_verdict(a['kind'], flows, value, day, rates.get(cur, 500), cur, building, round(my_running) if a['kind'] == 'vehicle' else 0,
                             basis if disposal else 'owned', note)
    return {'value': M(value, cur), 'status': disposal['status'] if disposal else 'owned', 'under_construction': building,
            'valuation': {'value': M(value, cur), 'as_of': day, 'basis': basis, 'note': note, 'depreciation_pct': dep, 'bought_on': bought},
            'funding': {'own': M(sum(x for _, x in own), cur), 'loan': M(sum(x for _, x in lent), cur), 'interest': M(sum(x for _, x in interest), cur),
                        'cost_to_date': M(v['cost'], cur), 'own_sources': [{'name': k, 'amount': M(x, cur)} for k, x in sorted(sources.items(), key=lambda kv: -kv[1])]},
            'verdict': {**{k: M(v[k], cur) for k in ('cost', 'gain', 'fd_gain', 'edge', 'net_cost')},
                        **{k: v[k] for k in ('annual_pct', 'fd_rate_bp', 'provisional', 'tone', 'text', 'assumptions')}}}


def _one_asset(req, id):
    ctx = insights.load(req)
    a = next((a for a in ctx['assets'] if a['id'] == id), None)
    if not a:
        raise ApiError(404, 'no such asset')
    return asset_json(a, ctx, _people(req.hh))


@route('GET', '/api/assets')
def assets(req):
    ctx, names = insights.load(req), _people(req.hh)
    return {'items': [asset_json(a, ctx, names) for a in ctx['assets']]}


@route('GET', '/api/assets/{id}')
def asset(req):
    return _one_asset(req, req.params['id'])


def _day(v):
    try:
        return date.fromisoformat(v).isoformat() == v
    except (TypeError, ValueError):
        return False


_int = lambda v, hi=10 ** 15: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= hi
_text = lambda v, n=200: isinstance(v, str) and len(v) <= n
# an auto-tag category's cost type: 'rent', or {cost_type: 'rent', from: '2026-08-01'} for a category that starts later
_cost_type = lambda x: (_text(x, 40) and bool(x.strip())) or (isinstance(x, dict) and set(x) <= {'cost_type', 'from'}
                                                               and _text(x.get('cost_type'), 40) and bool(x['cost_type'].strip())
                                                               and (not x.get('from') or _day(x['from'])))
DETAIL_CHECKS = {  # the details the asset pages read; other keys stay free-form (label: text or number)
    'market_value': lambda v: isinstance(v, dict) and _int(v.get('minor')) and _day(v.get('as_of')) and _text(v.get('source', '')),
    'disposal': lambda v: isinstance(v, dict) and v.get('status') in ('sold', 'written_off') and _day(v.get('on'))
    and _int(v.get('proceeds_minor')) and _text(v.get('note', '')),
    'area_sqft': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 10 ** 6,
    'depreciation_pct': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100,
    'bought_on': _day, 'paid_cash_minor': _int, 'builder': _text,
    'photo_url': lambda v: _text(v, 500) and re.fullmatch(r'https://[^\s"<>]+', v) is not None,
    # an uploaded photo, resized on the phone: an inline image only, under 90 KB
    'photo': lambda v: _text(v, 90_000) and re.fullmatch(r'data:image/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+', v) is not None,
    'fund_id': lambda v: _text(v, 32),  # a rented home's rent pot
    'auto_tag': lambda v: isinstance(v, dict) and set(v) <= {'currency', 'country', 'categories', 'from'}
    and (not v.get('currency') or (_text(v['currency'], 3) and v['currency'].isalpha())) and _text(v.get('country', ''), 3)
    and (not v.get('from') or _day(v['from'])) and isinstance(v.get('categories'), dict) and len(v['categories']) <= 20
    and all(_text(k, 40) and _cost_type(x) for k, x in v['categories'].items()),
}


def _details(cols, old=None):
    """Check the known detail keys; on an edit, merge into the stored details (a key sent as null is removed)."""
    if 'details' not in cols:
        return cols
    new = {**json.loads(old or '{}'), **json.loads(cols['details'])}
    for k, v in list(new.items()):
        if v is None:
            del new[k]
        elif k in DETAIL_CHECKS and not DETAIL_CHECKS[k](v):
            raise ApiError(400, f'details.{k} is not valid')
        elif k not in DETAIL_CHECKS and not (_text(v) or isinstance(v, (int, float))):
            raise ApiError(400, f'details.{k} must be text or a number')
    return {**cols, 'details': json.dumps(new)}


@route('POST', '/api/assets')
def asset_add(req):
    cols = clean(req.hh, 'assets', req.json, True)
    if cols['kind'] == 'home':  # a rented home starts with the usual auto-tag rule, shown and editable on its page
        cols['details'] = json.dumps({'auto_tag': HOME_AUTO_TAG, **json.loads(cols.get('details') or '{}')})
    row = req.hh.insert('assets', created_at=now(), **_details(cols))
    return 201, _one_asset(req, row['id'])


@route('PATCH', '/api/assets/{id}')
def asset_edit(req):
    a = _get(req.hh, 'assets', req.params['id'], 'asset')
    req.hh.update('assets', req.params['id'], **_details(clean(req.hh, 'assets', req.json, False), a['details']))
    return _one_asset(req, req.params['id'])


@route('DELETE', '/api/assets/{id}')
def asset_delete(req):
    _get(req.hh, 'assets', req.params['id'], 'asset')
    req.hh.update('assets', req.params['id'], sold_at=now())
    return deleted(req.params['id'])


def _tranche(req, cols, m=None):
    """A milestone marked disbursed is a tranche of a loan: the one named, else the milestone's, else the asset's."""
    if cols.get('disbursed_on'):
        cols['liability_id'] = cols.get('liability_id') or (m or {}).get('liability_id') or req.hh.get('assets', req.params['id'])['liability_id']
        if not cols['liability_id']:
            raise ApiError(400, 'link a loan to this property (or send liability_id) before marking a tranche disbursed')
    return cols


@route('POST', '/api/assets/{id}/milestones')
def milestone_add(req):
    _get(req.hh, 'assets', req.params['id'], 'asset')
    req.hh.insert('asset_milestones', asset_id=req.params['id'], **_tranche(req, clean(req.hh, 'asset_milestones', req.json, True)))
    return 201, _one_asset(req, req.params['id'])


def _milestone(req):
    m = req.hh.get('asset_milestones', req.params['mid'])
    if not m or m['asset_id'] != req.params['id']:
        raise ApiError(404, 'no such milestone')
    return m


@route('PATCH', '/api/assets/{id}/milestones/{mid}')
def milestone_edit(req):
    cols = _tranche(req, clean(req.hh, 'asset_milestones', req.json, False), _milestone(req))
    if cols.get('paid_txn_id') and not cols.get('paid_on'):
        cols['paid_on'] = req.hh.get('transactions', cols['paid_txn_id'])['day']
    req.hh.update('asset_milestones', req.params['mid'], **cols)
    return _one_asset(req, req.params['id'])


@route('DELETE', '/api/assets/{id}/milestones/{mid}')
def milestone_delete(req):
    _milestone(req)
    req.hh.run('DELETE FROM asset_milestones WHERE id = :id AND household_id = :hid', id=req.params['mid'])
    return deleted(req.params['mid'])


@route('POST', '/api/assets/{id}/costs')
def asset_cost(req):
    _get(req.hh, 'assets', req.params['id'], 'asset')
    txn_id, kind = _txn(req.hh, req.json.get('txn_id')), req.json.get('cost_type')
    if not isinstance(kind, str) or not kind.strip() or len(kind) > 40:
        raise ApiError(400, 'cost_type is required (fuel, service, insurance…)')
    req.hh.run('DELETE FROM asset_costs WHERE txn_id = :t AND household_id = :hid', t=txn_id)  # a cost belongs to one asset
    req.hh.insert('asset_costs', asset_id=req.params['id'], txn_id=txn_id, cost_type=kind.strip().lower())
    return _one_asset(req, req.params['id'])


@route('PUT', '/api/assets/{id}/sharers')
def asset_sharers(req):
    aid = req.params['id']
    _get(req.hh, 'assets', aid, 'asset')
    items = req.json.get('items')
    if not isinstance(items, list):
        raise ApiError(400, 'items must be a list')
    rows = []
    for s in items:
        if not isinstance(s, dict) or not isinstance(s.get('share_pct'), int) or not 0 < s['share_pct'] <= 100 or not isinstance(s.get('cost_type'), str):
            raise ApiError(400, 'each sharer needs cost_type, member_id or contact_id, and share_pct 1-100')
        refs = clean(req.hh, 'liabilities', {k: s[k] for k in ('member_id', 'contact_id') if s.get(k)}, False)
        if len(refs) != 1:
            raise ApiError(400, 'each sharer needs exactly one of member_id or contact_id')
        rows.append({'cost_type': s['cost_type'].strip().lower() or '*', 'member_id': refs.get('member_id'), 'contact_id': refs.get('contact_id'),
                     'share_pct': s['share_pct']})
    with req.db.tx():
        req.hh.run('DELETE FROM asset_sharers WHERE asset_id = :a AND household_id = :hid', a=aid)
        for r in rows:
            req.hh.insert('asset_sharers', asset_id=aid, **r)
    return _one_asset(req, aid)


# ---------- claims ----------

def claim_rows(ctx):
    """Claims with items, expected (items' total), received (reimbursements), status, age and a suggested reimbursement."""
    if 'claim_rows' in ctx:
        return ctx['claim_rows']
    ctx['claim_rows'] = out = []
    items = defaultdict(list)
    for tid, cid in ctx['claimed'].items():
        if tid in ctx['by_id']:
            items[cid].append(ctx['by_id'][tid])
    linked = {t['id'] for t in ctx['raw_txns'] if t['claim_id']}
    today = date.fromisoformat(ctx['today'])
    for c in ctx['claim_table']:
        its = sorted(items[c['id']], key=lambda t: t['day'])
        # the sheet's own total when the claim has one; else the items' most common currency (never just the first item's)
        cur = c.get('total_currency') or (Counter(t['currency'] for t in its).most_common(1)[0][0] if its else ctx['cur'])
        expected = c['total_minor'] if c.get('total_minor') is not None else \
            sum(engine.conv(ctx['claim_part'].get(t['id'], t['amount_minor']), t['currency'], cur, ctx['r']) for t in its)
        got = [t for t in ctx['raw_txns'] if t['claim_id'] == c['id'] and t['direction'] == 'credit']
        received = sum(engine.conv(t['amount_minor'], t['currency'], cur, ctx['r']) for t in got)
        status = c['status'] if not received else 'paid' if received >= expected - 1 else 'partly'
        suggestion = None
        if its and status not in ('paid', 'rejected'):
            first, last = its[0]['day'], (date.fromisoformat(its[-1]['day'][:10]).toordinal())
            hits = [t for t in ctx['raw_txns'] if t['direction'] == 'credit' and t['currency'] == cur and t['id'] not in linked
                    and t['purpose'] not in ('transfer',) and first <= t['day'] and date.fromisoformat(t['day']).toordinal() - last <= 90
                    and abs(t['amount_minor'] - (expected - received)) <= max(100, (expected - received) * 0.01)]
            if hits:
                h = hits[0]
                suggestion = {'txn_id': h['id'], 'day': h['day'], 'amount': M(h['amount_minor'], h['currency'])}
        since = c['submitted_on'] or c['created_at'][:10]
        out.append({'id': c['id'], 'name': c['name'], 'payer': c['payer'], 'status': status, 'member_id': c['member_id'],
                    'items': txn_views(ctx, its), 'expected': M(expected, cur), 'received': M(received, cur),
                    'age_days': (today - date.fromisoformat(since)).days, 'submitted_on': c['submitted_on'], 'suggestion': suggestion,
                    'reimbursement_txn_ids': [t['id'] for t in got]})
    return out


def _one_claim(req, id):
    c = next((c for c in claim_rows(insights.load(req)) if c['id'] == id), None)
    if not c:
        raise ApiError(404, 'no such claim')
    return c


def _add_items(req, cid, ids, parts=None):
    """`parts`: txn id -> claimed Money when the claim covers only part of it (the imported sheet's claimed column)."""
    if not isinstance(ids, list):
        raise ApiError(400, 'txn_ids must be a list')
    for tid in ids:
        _txn(req.hh, tid)
        part = (parts or {}).get(tid) or {}
        if not req.hh.one('SELECT txn_id FROM claim_items WHERE txn_id = :t AND household_id = :hid', t=tid):
            req.db.run('INSERT INTO claim_items (claim_id, household_id, txn_id, claimed_minor, claimed_currency) VALUES (:c, :h, :t, :m, :cur)',
                       c=cid, h=req.hh.hid, t=tid, m=part.get('minor'), cur=part.get('currency'))
        set_meta(req.hh, tid, purpose='claim', claim_id=cid, set_by='user', confidence=1.0)


@route('GET', '/api/claims')
def claims(req):
    rows = claim_rows(insights.load(req))
    pending = defaultdict(int)
    for c in rows:
        if c['status'] not in ('paid', 'rejected'):
            pending[c['expected']['currency']] += max(0, c['expected']['minor'] - c['received']['minor'])
    return {'items': rows, 'pending': [M(v, k) for k, v in sorted(pending.items()) if v]}


@route('GET', '/api/claims/{id}')
def claim(req):
    return _one_claim(req, req.params['id'])


@route('POST', '/api/claims')
def claim_add(req):
    b = dict(req.json)
    b.setdefault('status', 'submitted' if b.get('txn_ids') else 'draft')
    cols = clean(req.hh, 'claims', b, True)
    if cols['status'] == 'submitted' and not cols.get('submitted_on'):
        cols['submitted_on'] = insights.today_in(None)
    with req.db.tx():
        row = req.hh.insert('claims', created_at=now(), member_id=cols.pop('member_id', None) or (req.member or {}).get('id'), **cols)
        _add_items(req, row['id'], b.get('txn_ids') or [], getattr(req, 'claim_parts', None))
    return 201, _one_claim(req, row['id'])


@route('PATCH', '/api/claims/{id}')
def claim_edit(req):
    _get(req.hh, 'claims', req.params['id'], 'claim')
    req.hh.update('claims', req.params['id'], **clean(req.hh, 'claims', req.json, False))
    return _one_claim(req, req.params['id'])


@route('DELETE', '/api/claims/{id}')
def claim_delete(req):
    cid = req.params['id']
    _get(req.hh, 'claims', cid, 'claim')
    ids = [r['txn_id'] for r in req.hh.run('SELECT txn_id FROM txn_meta WHERE claim_id = :c AND household_id = :hid', c=cid)]
    with req.db.tx():
        req.hh.run("UPDATE txn_meta SET claim_id = NULL, purpose = 'spend', set_by = 'rule', confidence = 0 "
                   "WHERE claim_id = :c AND household_id = :hid AND purpose = 'claim'", c=cid)
        req.hh.run("UPDATE txn_meta SET claim_id = NULL, purpose = 'income', set_by = 'rule', confidence = 0 "
                   "WHERE claim_id = :c AND household_id = :hid", c=cid)
        req.hh.run('DELETE FROM claim_items WHERE claim_id = :c AND household_id = :hid', c=cid)
        req.hh.run('DELETE FROM claims WHERE id = :c AND household_id = :hid', c=cid)
    reclassify(req.hh, ids)
    return deleted(cid)


@route('POST', '/api/claims/{id}/items')
def claim_items(req):
    _get(req.hh, 'claims', req.params['id'], 'claim')
    with req.db.tx():
        _add_items(req, req.params['id'], req.json.get('txn_ids'))
    return _one_claim(req, req.params['id'])


@route('POST', '/api/claims/{id}/paid')
def claim_paid(req):
    """The reimbursement arrived: `txn_id`, else the suggested matching credit, else just mark it paid."""
    cid = req.params['id']
    _get(req.hh, 'claims', cid, 'claim')
    tid = req.json.get('txn_id') or ((_one_claim(req, cid)['suggestion'] or {}).get('txn_id'))
    if tid:
        _txn(req.hh, tid)
        set_meta(req.hh, tid, purpose='reimbursement', claim_id=cid, set_by='user', confidence=1.0)
    else:
        req.hh.update('claims', cid, status='paid')
    return _one_claim(req, cid)


# ---------- trips ----------

TRIP_STATUS = ('personal', 'missed', 'claimed', 'unreviewed', 'excluded')  # excluded: taken off the trip
COUNTRY_CUR = {'sa': 'SAR', 'saudi arabia': 'SAR', 'ksa': 'SAR', 'in': 'INR', 'india': 'INR', 'ae': 'AED', 'uae': 'AED',
               'united arab emirates': 'AED', 'us': 'USD', 'usa': 'USD', 'united states': 'USD', 'gb': 'GBP', 'uk': 'GBP',
               'united kingdom': 'GBP', 'qa': 'QAR', 'qatar': 'QAR', 'bh': 'BHD', 'bahrain': 'BHD', 'kw': 'KWD', 'kuwait': 'KWD',
               'om': 'OMR', 'oman': 'OMR', 'eg': 'EGP', 'egypt': 'EGP'}
NOT_EXPENSE = {'transfer', 'income', 'ignore', 'loan_payment', 'saving', 'asset', 'repaid', 'reimbursement', 'borrow', 'repay', 'lend'}
HOME_BILLS = {'Rent', 'Rent & EMI', 'Utilities', 'Bills & Utilities'}  # paid while away, but for home: not trip spending
FEE_CATEGORIES = {'Fees & interest', 'Government & fees'}


def trip_currency(trip):
    return COUNTRY_CUR.get((trip['country'] or '').strip().lower())


def trip_expenses(trip, ctx):
    """[(txn, status)]: debits in the trip's window (in its country's currency; on a trip abroad also in the base currency, so
    flights and hotels billed in SAR count, while on a trip home, base-currency spending back in Saudi does not) plus anything tagged to it.
    Home bills paid in the window (a commitment's payment, rent and utilities) are left out unless tagged; `excluded` takes one off.
    In a claim → claimed; else the tag; else unreviewed."""
    cur, home = trip_currency(trip), ctx['house'].get('home_currency') or 'INR'
    tags = {r['txn_id']: r['status'] for r in ctx['trip_tags'] if r['trip_id'] == trip['id']}
    out = []
    for t in ctx['raw_txns']:
        inside = (t['direction'] == 'debit' and trip['start_on'] <= t['day'] <= trip['end_on'] and t['purpose'] not in NOT_EXPENSE
                  and (not cur or t['currency'] == cur or (t['currency'] == ctx['cur'] and cur != home))
                  and not t['commitment_id'] and t['category'] not in HOME_BILLS)
        if tags.get(t['id']) == 'excluded':
            continue
        if inside or t['id'] in tags:
            out.append((t, 'claimed' if t['id'] in ctx['claimed'] else tags.get(t['id'], 'unreviewed')))
    return out


def trip_json(trip, ctx, full=False):
    """Totals: total = spent; claimed = what the claims cover; burden = the rest (personal, missed, unreviewed and the
    unclaimed part of claimed bills); personal/missed/unreviewed = those expenses' amounts; fees = the part of spent that
    is bank charges (FX markup and the VAT on it); reimbursed = what its claims have paid back. Full adds per-expense splits."""
    cur, base = trip_currency(trip) or ctx['cur'], ctx['cur']
    exp = sorted(trip_expenses(trip, ctx), key=lambda x: (x[0]['day'], x[0]['id']))
    sums, sums_base = defaultdict(float), defaultdict(float)
    groups = {'category': defaultdict(lambda: defaultdict(float)), 'day': defaultdict(lambda: defaultdict(float))}
    splits = []
    for t, st in exp:
        amt = t['amount_minor']
        part = ctx['claim_part'].get(t['id'], amt) if st == 'claimed' else 0
        for d, c in ((sums, cur), (sums_base, base)):
            a, p = (engine.conv(x, t['currency'], c, ctx['r']) for x in (amt, part))
            d['total'] += a
            d['spent'] += a
            d['burden'] += a - p
            d[st] += p if st == 'claimed' else a
            if t['purpose'] == 'fee' or t['category'] in FEE_CATEGORIES:  # FX markup, VAT on it, card charges: shown on their own line
                d['fees'] += a
            if d is sums:
                splits.append((part, a, p))
                for g in (groups['category'][t['category']], groups['day'][t['day']]):
                    g['spent'] += a
                    g['claimed'] += p
                    g['burden'] += a - p
    keys = ('total', 'spent', 'claimed', 'burden', 'personal', 'missed', 'unreviewed', 'fees', 'reimbursed')
    trio = lambda g: {k: M(g[k], cur) for k in ('spent', 'claimed', 'burden')}
    claim_ids = sorted({ctx['claimed'][t['id']] for t, _ in exp if t['id'] in ctx['claimed']})
    claims = [c for c in ctx.setdefault('claim_list', claim_rows(ctx)) if c['id'] in claim_ids]
    for d, c in ((sums, cur), (sums_base, base)):  # what the company has paid back so far on this trip's claims
        d['reimbursed'] = sum(engine.conv(x['received']['minor'], x['received']['currency'], c, ctx['r']) for x in claims)
    out = {'id': trip['id'], 'name': trip['name'], 'city': trip['city'], 'country': trip['country'], 'start_on': trip['start_on'],
           'end_on': trip['end_on'], 'kind': trip['kind'], 'currency': cur, 'claim_ids': claim_ids,
           'totals': {k: M(sums[k], cur) for k in keys}, 'totals_base': {k: M(sums_base[k], base) for k in keys}, 'count': len(exp),
           'by_category': [{'category': k, **trio(g)} for k, g in sorted(groups['category'].items(), key=lambda kv: -kv[1]['spent'])],
           'by_day': [{'day': k, **trio(g)} for k, g in sorted(groups['day'].items())]}
    if full:
        views = txn_views(ctx, [ctx['by_id'][t['id']] for t, _ in exp])
        out['expenses'] = [{**v, 'trip_status': st, 'claimed': M(part, t['currency']), 'burden': M(t['amount_minor'] - part, t['currency']),
                            'claimed_trip': M(p, cur), 'burden_trip': M(a - p, cur)}
                           for v, (t, st), (part, a, p) in zip(views, exp, splits)]
        out['claims'] = claims
    return out


def _trip(req, ctx=None):
    ctx = ctx or insights.load(req)
    trip = next((t for t in ctx['trips'] if t['id'] == req.params['id']), None)
    if not trip:
        raise ApiError(404, 'no such trip')
    return trip, ctx


@route('GET', '/api/trips')
def trips(req):
    ctx = insights.load(req)
    return {'items': [trip_json(t, ctx) for t in ctx['trips']]}


@route('GET', '/api/trips/{id}')
def trip(req):
    t, ctx = _trip(req)
    return trip_json(t, ctx, full=True)


@route('POST', '/api/trips')
def trip_add(req):
    cols = clean(req.hh, 'trips', req.json, True)
    if cols['end_on'] < cols['start_on']:
        raise ApiError(400, 'end_on must be on or after start_on')
    req.params['id'] = req.hh.insert('trips', created_at=now(), **cols)['id']
    return 201, trip(req)


@route('PATCH', '/api/trips/{id}')
def trip_edit(req):
    t = _get(req.hh, 'trips', req.params['id'], 'trip')
    cols = clean(req.hh, 'trips', req.json, False)
    if cols.get('end_on', t['end_on']) < cols.get('start_on', t['start_on']):
        raise ApiError(400, 'end_on must be on or after start_on')
    req.hh.update('trips', req.params['id'], **cols)
    return trip(req)


@route('DELETE', '/api/trips/{id}')
def trip_delete(req):
    _get(req.hh, 'trips', req.params['id'], 'trip')
    req.hh.run('DELETE FROM trip_txns WHERE trip_id = :t AND household_id = :hid', t=req.params['id'])
    req.hh.run('DELETE FROM trips WHERE id = :t AND household_id = :hid', t=req.params['id'])
    return deleted(req.params['id'])


@route('POST', '/api/trips/{id}/tag')
def trip_tag(req):
    _get(req.hh, 'trips', req.params['id'], 'trip')
    ids, status = req.json.get('txn_ids'), req.json.get('status')
    if status not in TRIP_STATUS or not isinstance(ids, list) or not ids:
        raise ApiError(400, 'send txn_ids and status: personal, missed, claimed, unreviewed or excluded')
    with req.db.tx():
        for tid in ids:
            _txn(req.hh, tid)
            req.hh.run('DELETE FROM trip_txns WHERE trip_id = :t AND txn_id = :x AND household_id = :hid', t=req.params['id'], x=tid)
            req.hh.run("INSERT INTO trip_txns (trip_id, household_id, txn_id, status, set_by) VALUES (:t, :hid, :x, :s, 'user')",
                       t=req.params['id'], x=tid, s=status)
    return trip(req)


@route('POST', '/api/trips/{id}/claim')
def trip_claim(req):
    """A claim from the trip: the given expenses, else every unreviewed or missed one."""
    t, ctx = _trip(req)
    ids = req.json.get('txn_ids')
    if ids is None:
        ids = [x['id'] for x, st in trip_expenses(t, ctx) if st in ('unreviewed', 'missed')]
    if not ids:
        raise ApiError(400, 'nothing on this trip is left to claim')
    req._json = {'name': req.json.get('name') or t['name'], 'payer': req.json.get('payer') or '', 'txn_ids': ids}
    return claim_add(req)


# ---------- claim import (the company's Excel) ----------

HEADS = [('claimed', r'claim|approv|reimburs'), ('date', r'date|\bday\b'), ('currency', r'curr|ccy'),
         ('amount', r'amount|amt|total|value|cost|price'), ('description', r'desc|detail|merchant|particular|item|narrat|vendor|expense|purpose|remark')]


CASH = re.compile(r'\b(%s)\s*([\d,]+(?:\.\d+)?)' % '|'.join(['INR', *engine.USD_PEGS]))  # only codes we can convert


def _money(v):
    """(minor, currency) from a cell; 'QAR 200.00 = SAR 216.00' is the first amount and its currency."""
    import statement
    m = CASH.search(v) if isinstance(v, str) else None
    if m:
        return statement.minor_of(m.group(2)), m.group(1)
    if isinstance(v, str) and re.search(r'[a-z]{3}', v, re.I):  # words ('Return flight — QR 117'), not an amount
        return None, None
    return statement.minor_of(v), None


def _claim_cards(grids):
    """The per-day 'manager view' layout: label | value rows ('Vendor', 'Claimed | QAR x = SAR y') in blocks,
    dated by the last heading line above them (the sheet's day, or a flight or stay heading)."""
    import statement
    out = []
    for grid in grids:
        day, desc, receipt = None, '', (None, None)
        for n, r in enumerate(grid, 1):
            cells = [(j, c) for j, c in enumerate(r) if c not in (None, '')]
            if len(cells) == 1:
                day = statement.day_of(cells[0][1]) or day
                desc, receipt = '', (None, None)
            elif len(cells) >= 2:
                label, value = str(cells[0][1]).strip().lower(), cells[1][1]
                if label in ('vendor', 'what / amount') and not desc:
                    desc = str(value).strip()[:200]
                elif label == 'receipt total':
                    receipt = _money(value)
                elif label == 'claimed' and day:
                    claimed, cur = _money(value)
                    amount = receipt[0] if receipt[0] and receipt[1] == cur else claimed  # the bill is what the card paid
                    if amount:
                        out.append({'row': n, 'day': day, 'description': desc, 'amount_minor': abs(amount),
                                    'claimed_minor': abs(claimed or amount), 'currency': cur})
    return out


def _claim_rows(grids):
    """Rows under the first header of each sheet that names a date and an amount; header words are matched loosely.
    Without such a header, the per-day card layout."""
    import statement
    found = []
    for grid in grids:
        for i, row in enumerate(grid[:20]):
            cols = {}
            for j, cell in enumerate(row):
                text = str(cell or '').strip().lower()
                key = next((k for k, rx in HEADS if k not in cols and text and re.search(rx, text)), None)
                if key:
                    cols[key] = j
            if 'date' not in cols or not ({'amount', 'claimed'} & set(cols)):
                continue
            out = []
            for n, r in enumerate(grid[i + 1:], i + 2):
                cell = lambda k: r[cols[k]] if k in cols and cols[k] < len(r) else None
                day = statement.day_of(cell('date'))
                (amount, c1), (claimed, c2) = _money(cell('amount')), _money(cell('claimed'))
                if not day or not (amount or claimed):
                    continue  # totals, notes and blank lines
                cur = str(cell('currency') or (c1 if amount else c2) or '').strip().upper()[:3]
                out.append({'row': n, 'day': day, 'description': str(cell('description') or '').strip()[:200], 'amount_minor': abs(amount or claimed),
                            'claimed_minor': abs(claimed) if claimed is not None else None, 'currency': cur if cur.isalpha() and len(cur) == 3 else None})
            found += out  # a header with nothing under it is a summary sheet
            break
    found = found or _claim_cards(grids)
    if found:
        return found
    raise ApiError(422, 'could not find the date and amount columns in that file')


@route('POST', '/api/claims/import')
def claims_import(req):
    """The company's claim sheet → a claim whose items are the matching transactions (date ± 3 days, amount within 1%,
    6% across currencies); rows with no match come back as `unmatched`."""
    import statement
    b = req.json
    name = b.get('file_name') if isinstance(b.get('file_name'), str) else ''
    try:
        data = base64.b64decode(b.get('data_base64') or '', validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise ApiError(400, 'data_base64 must be base64')
    if not data:
        raise ApiError(400, 'data_base64 is required')
    ctx, trip = insights.load(req), None
    if b.get('trip_id'):
        req.params['id'] = b['trip_id']
        trip, ctx = _trip(req, ctx)
    ext = name.lower().rsplit('.', 1)[-1]
    try:
        grids = statement._csv(data) if ext == 'csv' else statement._xls(data) if ext == 'xls' else statement._xlsx(data)
    except Exception:  # a broken or locked file is the user's to fix, not a 500
        raise ApiError(422, 'could not read that file: send the claim as .xlsx, .xls or .csv')
    rows = _claim_rows(grids)
    default_cur = (trip_currency(trip) if trip else None) or ctx['cur']
    pool = [t for t, _ in trip_expenses(trip, ctx)] if trip else [t for t in ctx['raw_txns'] if t['direction'] == 'debit']
    pool = [t for t in pool if t['id'] not in ctx['claimed']]
    used, matched, unmatched = set(), [], []
    for r in rows:
        cur, best = r['currency'] or default_cur, None
        for t in pool:
            if t['id'] in used:
                continue
            days = abs((date.fromisoformat(t['day']) - date.fromisoformat(r['day'])).days)
            try:
                diff = abs(engine.conv(t['amount_minor'], t['currency'], cur, ctx['r']) - r['amount_minor'])
            except ValueError:  # a currency we have no rate for: that row stays unmatched
                continue
            tol = max(100, r['amount_minor'] * (0.01 if t['currency'] == cur else 0.06))  # a QAR bill on a SAR card carries ~2-5% FX fee
            if days <= 3 and diff <= tol and (best is None or (days, diff) < best[0]):
                best = ((days, diff), t)
        out = {'row': r['row'], 'day': r['day'], 'description': r['description'], 'amount': M(r['amount_minor'], cur),
               'claimed': M(r['claimed_minor'], cur) if r['claimed_minor'] is not None else None}
        if best:
            used.add(best[1]['id'])
            matched.append({**out, 'txn_id': best[1]['id']})
        else:
            unmatched.append(out)
    claim = None
    if matched:
        stem = re.sub(r'\.[^.]+$', '', name).strip()
        req._json = {'name': (trip['name'] if trip else stem or 'Imported claim')[:200], 'txn_ids': [m['txn_id'] for m in matched]}
        req.claim_parts = {m['txn_id']: m['claimed'] for m in matched if m['claimed']}
        claim = claim_add(req)[1]
    return (201 if claim else 200), {'claim': claim, 'matched': matched, 'unmatched': unmatched}


# ---------- settings ----------

def settings_json(s):
    return {'salary': M(s['salary_minor'], s['salary_currency'] or 'SAR') if s['salary_minor'] else None, 'salary_day': s['salary_day'],
            'emergency_months': s['emergency_months'], 'debt_strategy': s['debt_strategy'], 'extra_to_debt_minor': s['extra_to_debt_minor'],
            'fd_rates_bp': s['fd_rates_bp']}


@route('GET', '/api/settings')
def settings_get(req):
    return settings_json(insights.settings(req.hh))


@route('PUT', '/api/settings')
def settings_put(req):
    b = dict(req.json)
    if isinstance(b.get('salary'), dict):  # accept the Money shape back as well as salary_minor + salary_currency
        b.setdefault('salary_minor', b['salary'].get('minor'))
        b.setdefault('salary_currency', b['salary'].get('currency'))
    elif 'salary' in b and b['salary'] is None:
        b['salary_minor'] = None
    checks = {'salary_minor': lambda v: isinstance(v, int) and v >= 0, 'salary_currency': lambda v: isinstance(v, str) and len(v) == 3 and v.isalpha(),
              'salary_day': lambda v: isinstance(v, int) and 1 <= v <= 31, 'emergency_months': lambda v: isinstance(v, (int, float)) and 0 <= v <= 24,
              'debt_strategy': lambda v: v in ('avalanche', 'snowball'), 'extra_to_debt_minor': lambda v: isinstance(v, int) and v >= 0,
              'fd_rates_bp': lambda v: isinstance(v, dict) and all(isinstance(c, str) and len(c) == 3 and _int(bp, 3000) for c, bp in v.items())}
    with req.db.tx():
        for k, ok in checks.items():
            if k not in b:
                continue
            v = b[k].upper() if k == 'salary_currency' and isinstance(b[k], str) else b[k]
            if v is not None and not ok(v):
                raise ApiError(400, f'{k} is not valid')
            req.hh.run('DELETE FROM settings WHERE household_id = :hid AND key = :k', k=k)
            req.hh.run('INSERT INTO settings (household_id, key, value) VALUES (:hid, :k, :v)', k=k, v=json.dumps(v))
    return settings_json(insights.settings(req.hh))
