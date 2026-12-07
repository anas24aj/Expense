# API v3 contract (household-first)

Base: `/api`. JSON in and out. Auth: `session` HttpOnly cookie (web), `Authorization: Bearer <device key>` (phones, only
`/api/ingest/sms`), MCP at `/mcp/<personal key>` or `/mcp` with Bearer. The current household is the `hh` cookie (set by
`POST /api/households/switch`), defaulting to the user's first household.

Conventions
- **Money**: responses use `{"minor": 12345, "currency": "SAR"}` (shown as `Money`). Requests send `amount_minor` (int) + `currency`.
- Ids are 32-char hex strings. Days `YYYY-MM-DD`, months `YYYY-MM`, times ISO-8601 UTC.
- Errors: `{"error": "human sentence"}` with 400/401/403/404/409/413/422/429. 500 never leaks internals (no exception name). A cookie-signed write (not GET) from another site is refused with 403: `Sec-Fetch-Site` must be same-origin or none, else `Origin` must match the host; Bearer calls are exempt. A phone key of a viewer (or a removed member) can only read.
- Lists return `{"items": [...]}` plus extra summary fields where noted. Deletes return `{"id": ..., "deleted": true}`.
- Every write returns the saved object in the same shape as its GET.

## Auth & account (`api/auth.py`)
| Method | Path | Body → Response |
|---|---|---|
| POST | /auth/signup | `{email, password, name}` → `{user, household}`; creates user + household "<name>'s family" + owner member; signs in. 409 if email taken; 429 after 5 an IP in 15 min (not for a local loader on SQLite or a call with no IP). Accepts `invite` token to join an existing household instead. |
| POST | /auth/login | `{login (email or username), password}` → `{user}`; 401 wrong, 429 locked (10 fails/15 min per IP, or 20 per account from any IP) |
| POST | /auth/logout | `{all?: true}` → `{ok}`; `all` signs this user out on every device (removing a member does too) |
| GET | /auth/me | → `{user: {id,email,username,name}, household: {id,name,base_currency,home_currency,timezone}, member: {id,display_name,role,relation}, households: [{id,name,role}]}` (401 if signed out) |
| POST | /auth/password | `{current, new}` → `{ok}` (other sessions end) |
| POST | /auth/forgot | `{email}` → `{ok}` always (429 after 10 an IP in 15 min, its own count: it never locks sign-in); emails a link if RESEND_API_KEY+MAIL_FROM, else owner sees it in household admin |
| POST | /auth/reset | `{token, password}` → `{user}` signed in; token single-use, 30 min |
| PATCH | /auth/me | `{name?, username?}` → user |

## Household & people (`api/households.py`)
| GET | /households/current | → `{household, members: [Member], contacts: [Contact], invites: [Invite]}` |
| PATCH | /households/current | `{name?, base_currency?, home_currency?, timezone?}` (admin) |
| POST | /households | `{name}` → household (user becomes owner) |
| POST | /households/switch | `{household_id}` → me |
| POST | /members | `{display_name, relation, role?, email?}` (admin) → Member; with email also creates an invite |
| PATCH/DELETE | /members/{id} | (admin) |
| POST | /invites/{id}/resend, DELETE /invites/{id} | (admin) → Invite with `link` |
| GET | /invites/{token}/preview | public → `{household_name, invited_by, email}` |
| POST | /contacts, PATCH/DELETE /contacts/{id} | `{name, email?, phone?}` → Contact (`on_app`: bool) |
| GET | /shared | (any signed-in user) splits other households recorded with you as their contact, matched by your email → `{items: [{household, you_owe: [Money], owed_to_you: [Money], lines: [{day, what, your_share}]}]}` |
| GET | /people | → `{items: [{kind: member|contact, id, name, relation, role, on_app, owes_you: [Money], you_owe: [Money], support_month: Money|null, support_plan: Money|null}]}` |
| GET | /devices | → `{items: [{id, name, platform, member_id, created_at, last_seen}]}` |
| POST | /devices | `{name, platform: iphone|android|other}` → `{device, key, sms_url (the batch route), setup: "<json string {url,key}>", shortcut_url}` (key shown once). On an iPhone the app copies `setup` and opens `shortcut_url`; the Shortcut's import question takes the paste when it is added, so the key lives inside the installed shortcut (no iCloud file, no run-by-name link). GET /devices also returns `shortcut_url` (SHORTCUT_URL, else `/ledger-sms.shortcut` when that signed file is in web/public; build and sign it with scripts/sign_shortcut.sh) and `install_url`: `/api/shortcut/<ticket>` (15-minute, one-phone ticket, no cookie needed) while the Jetson has Mac-signed slots in /var/lib/expense/shortcuts (`scripts/sign_shortcut.sh slots 10`); GET on it makes an iPhone device from the slot's built-in key and sends that signed file once. The app opens both links with target=_blank, because a download inside the Home Screen app leaves it stuck |
| DELETE | /devices/{id} | revoke |
| GET/POST/DELETE | /mcp-key | → `{url}` personal read-only MCP connector link, or null; POST makes/rotates, DELETE revokes |

Member: `{id, display_name, relation, role, user_id|null, email|null}`. Contact: `{id, name, email, phone, on_app}`.

## Ledger (`api/ledger.py`)
| GET | /accounts | → `{items: [Account]}` Account: `{id, kind, institution, name, currency, country, last4, owner_member_id, visibility, balance: Money|null, balance_at, credit_limit: Money|null, used_pct|null, due_day, statement_day, rate_bp, archived}` |
| POST/PATCH/DELETE | /accounts, /accounts/{id} | create/update/archive |
| PATCH | /members/{id}, /contacts/{id} `photo` | small profile photo: `data:image/jpeg|png|webp;base64,…` under 64 KB, or null. Remote URLs are refused. Returned as `photo` on members, contacts and /people as a URL, `/api/photo/{member|contact}/{id}?v=<hash>` (GET: the image, household only, `Cache-Control: private, immutable`), or null |
| POST | /accounts/{id}/used-by | `{person:{kind,id}, from, to, purpose?}`: every debit on the account in the dates becomes that person's (`lend` for contacts, `support` for members) → `{account_id, tagged}` |
| GET | /transactions | query `month, account_id, category, purpose, member_id, q, review=1, limit, before` → `{items: [Txn], next_before}` |
| GET | /transactions/{id} | → Txn + `{raw: sender/body|null, links: [...], splits: [...], claim|null}` |
| POST | /transactions | manual `{account_id?, day, amount_minor, currency, direction, merchant, category?, purpose?, note?}`. No `account_id` key: the member's last-used account in that currency, else the first bank/card/wallet; `account_id: null` is an explicit cash entry |
| PATCH | /transactions/{id} | `{category?, purpose?, person: {kind, id}?, note?, liability_id?: id|null (link to a loan; implies purpose loan_payment), apply_to_merchant?: bool, fund_id?: id|null (into or out of a rent pot; same currency)}` → Txn (writes merchant_rules when apply_to_merchant). Txn carries `fund_id` |
| POST | /transactions/{id}/split | `{shares: [{member_id|contact_id, share_minor}]}` → Txn |
| POST | /transactions/{id}/link | `{to_txn_id, kind: transfer|refund|repayment|deposit}` (deposit: money held and given back, e.g. a car-rental hold; the debit becomes `lend`, the credit `repaid`, so neither leg is spend or income) / DELETE /transactions/{id}/link/{link_id} |
| DELETE | /transactions/{id} | soft delete |
| GET | /review | → `{items: [Txn + suggestions: [{purpose, category, person, label}]], count}` low-confidence first |
| GET | /categories | → `{items: [{id, name, parent, kind, icon}]}` |
| POST | /settle | `{person: {kind,id}, currency, txn_id?}` mark balances with a person settled |

Txn: `{id, day, occurred_at, amount: Money, direction, merchant, category, purpose, confidence, account_id, account_name, member_id, note, source, person: {kind,id,name}|null, split_mine: Money|null, claim_id|null, commitment_id|null, liability_id|null}`

## Ingestion (`api/ingest.py`)
| POST | /ingest/sms | device auth. `{sender, body, received_at?}` → 201 `{stored: true, transaction: Txn}` / 200 `{stored: false, reason}` |
| POST | /ingest/sms/batch | session auth (web paste) or device Bearer key (Android app, iOS Shortcut). `{messages: [{sender, body, received_at}]}` or one flat `{sender?, body, received_at?}`; `received_at` ISO-8601 or epoch ms → `{received, stored}` |
| POST | /ingest/statement | `{account_id, file_name, data_base64, password?}` → `{statement, rows, new, duplicates}` (reuses statement.py) |
| GET | /ingest/statements | → `{items: [{id, account_id, file_name, period_from, period_to, rows, imported_at}]}`; DELETE /ingest/statements/{id} |
| GET | /ingest/log | → `{items: [{at, device, sender, outcome}]}` last 50 deliveries (for "is my phone sending?") |

Pipeline per message: parse.py → account match (last4/sender) or auto-create account → dedupe → classify (transfer pairing, liability/commitment/asset match, merchant_rules, merchants dataset, fee words) → txn_meta with confidence.

## Plan (`api/plan.py`)
| GET/POST/PATCH/DELETE | /liabilities[/{id}] | Liability: `{id, kind, name, lender, currency, principal, outstanding: Money, rate_bp, emi: Money, due_day, start_on, end_on, paid_pct, payoff_month, interest_month: Money, account_id, contact_id}` |
| GET/POST/PATCH/DELETE | /commitments[/{id}] | Commitment: `{id, name, kind, amount: Money, cycle_months, next_due, end_on, country, match_pattern, account_id, liability_id, asset_id, for_member_id, shares: [{member_id|contact_id, name, share: Money, paid_this_cycle}], status: paid|due|overdue|upcoming, last_paid: {day, txn_id}|null, fund_id|null}` |
| GET | /commitments/detect | → `{items: [suggested Commitment without id + evidence_txn_ids]}` |
| POST | /commitments/{id}/paid | `{txn_id?, amount_minor?, payer?: {kind,id}}` mark this cycle paid (by me or a sharer) |
| GET/POST/PATCH/DELETE | /funds[/{id}] | Fund: `{id, name, target: Money, due_on, saved: Money, monthly: Money, on_track, commitment_id}`; POST /funds/{id}/move `{amount_minor}` |
| GET/POST/PATCH/DELETE | /assets[/{id}] | Asset: `{id, kind, name, currency, cost, value, paid: Money, financed: Money, remaining: Money, milestones: [...], next_milestone, monthly_cost: Money, my_monthly_cost: Money, costs_by_type: {type: Money}, sharers: [...], liability_id, details}`; POST /assets/{id}/milestones, PATCH/DELETE /assets/{id}/milestones/{mid}; POST /assets/{id}/costs `{txn_id, cost_type}`; PUT /assets/{id}/sharers `{items: [{cost_type, member_id|contact_id, share_pct}]}` |
| GET/POST/PATCH/DELETE | /claims[/{id}] | Claim: `{id, name, payer, status, member_id, items: [Txn], expected: Money, received: Money, age_days, submitted_on}`; list adds `pending: [Money]`; POST /claims/{id}/items `{txn_ids}`; POST /claims/{id}/paid `{txn_id}` |
| GET/PUT | /settings | `{salary: Money|null, salary_day, emergency_months, debt_strategy: avalanche|snowball, extra_to_debt_minor}` |

## Insights (`api/insights.py`, math in engine.py)
| GET | /insights/month?month= | `{month, currency, income, spent, committed_due, committed_paid, set_aside, free, by_category: [{category, amount: Money}], by_purpose, owed_by_you: {loans, cards, bnpl, people, total}, owed_to_you: {people, claims, total}, interest_month, fx: {SAR_INR, at}, by_currency: [{currency, spent, income, loss, trend: [{month, spent, income}] (12), by_category}]}` (all Money in base currency except `by_currency`: each currency as spent, never converted, SAR then INR; Home shows these) |
| GET | /insights/lookahead?months=12 | `{months: [{month, income, commitments, funds, everyday, people: Money, free, warnings}], debt_free: {month|null, months|null}, interest_per_month: Money, people_open: [{person: {kind, id, name}, open: Money, remind_on}]}`. `people`: open lending balances with a reminder in that month (overdue ones in this month), + coming back / − to pay, already in `free`. Undated balances are only listed in `people_open`. |
| GET | /insights/whatif?amount_minor=&currency=&pay=cash|card|emi&months= | `{verdict: ok|tight|no, why, month_free_after, debt_free_before, debt_free_after, delay_months, extra_interest}` |
| GET | /insights/advice | `{emergency: {months_covered, target: Money}, steps: [{title, why, amount: Money|null}]}` |
| GET | /insights/home | one call for the Home screen: `{month (as above), next_dues: [Commitment ×5], lookahead (6 months), review_count, alerts: [{level, text, link}], countries: [{country SA|IN, due, cash, short, move}]}` (countries: cash in the accounts against the next 30 days, each in its own currency) |

## MCP (`api/mcp.py`)
JSON-RPC 2.0 over POST (`initialize`, `tools/list`, `tools/call`, `ping`). Tools read the same functions as the API:
`get_home, get_month, get_lookahead, what_if, list_transactions, search_transactions, get_people, get_commitments, get_liabilities, get_claims, get_assets, get_advice, add_transaction, set_purpose`.

## Trips (added 2026-11-23, owner request; `api/plan.py`, migration 004_trips.sql)
A trip is a date window and a place. Every transaction in the window (and, when known, in that place/currency) belongs
to it automatically. A trip's expenses are each `claimed` (in a claim), `personal` (not claimable), `missed` (should
have been claimed) or `unreviewed`. A business trip with a claim shows what isn't claimed yet so nothing is lost.
| GET | /trips | `{items: [Trip]}` Trip: `{id, name, city, country, start_on, end_on, kind: business|personal, claim_ids: [], totals: {total, spent, claimed, burden, personal, missed, unreviewed} (Money in trip currency + base), count, by_category: [{category, spent, claimed, burden}], by_day: [{day, spent, claimed, burden}]}` |
| POST/PATCH/DELETE | /trips[/{id}] | `{name, city, country, start_on, end_on, kind}` |
| GET | /trips/{id} | Trip + `expenses: [Txn + {trip_status, claimed, burden, claimed_trip, burden_trip}]` (by day, oldest first), `claims: [Claim]` |
| POST | /trips/{id}/tag | `{txn_ids, status: personal|missed|claimed|unreviewed}` |
| POST | /trips/{id}/claim | `{name, txn_ids?}` create a claim from the trip (default: all unreviewed + missed business expenses) |
| POST | /claims/import | `{file_name, data_base64, trip_id?}` the company claim Excel: rows (date, description, amount, currency, claimed amount) → claim + items matched to transactions (amount ± FX tolerance, date ± 3 days); unmatched rows returned as `unmatched` |
Spending reports exclude `claimed` and `missed` trip expenses until reimbursed (they're money expected), include `personal`.
Trip totals also carry `fees` (bank/FX fees and their VAT inside the trip) and `reimbursed` (received on the trip's claims). Home bills
(rent, utilities, rows matched to a commitment) inside the window are left out unless tagged; status `excluded` drops a row from the trip.

## Overview (redesign, 2026-11-23; `api/overview.py`, no migration)
| GET | /insights/networth | `{currency, fx, assets, liabilities, net, countries: [{code: SA|IN|OTHER, currency, cash, property, cards, loans, assets, liabilities, net, net_base}], losses: {month, year, loan_interest_month, items}}`. A card or loan account tracked by a liability counts once. Losses are Month's "lost" (spend_split) for this month and the last 12; `loan_interest_month` is the EMI interest part of it. `losses.by_currency: [{currency, month, year, loan_interest_month}]` is the same per currency as charged (currencies with nothing in 12 months left out). |
| GET | /insights/plan | `{currency, fx, months: [this, next]}` each `{month, income, out, surplus, short, lines: [{kind: commitment|emi|card|person|fund, name, amount, base, day, country, account_id, account_name, paid, counted, link}], pay_from: [{account_id, account_name, currency, total, items}], move_to_india: {amount, inr, by, from, to}|null, india: {due, cash}, by_currency: [{currency, income, out, revolving, left}]}` (per currency, never added: income from salary history in its own currency, the rest of the expected income in the salary currency; `left` < 0 is short in that currency). Next month's card bill is the 3-month average. |
| GET | /insights/movements?month= | `{month, currency, groups: [{key: remit|cards|own|family|to_people|from_people, title, total, items: [{from, to, amount, received, count, txn_ids}]}]}` from → to lines; replaces the removed `/insights/flows` Sankey. |
| GET | /people/{kind}/{id} | `{person, shared: [{txn, share, settled, splits}], sent, received, shared_costs, totals: {shared, their_part, sent, received}}` |
| GET | /people/{kind}/{id}/lending | `{items: [{currency, open: Money (+ they owe you, − you owe them), remind_on, lent: [Loan], borrowed: [Loan]}]}`, Loan = `{txn_id, day, what, amount, returned, open, repayments: [{txn_id, day, amount}]}`. Only `lend`/`repaid`/`borrow`/`repay` rows since the last settle-up with that person (splits and pots stay in /people's owes_you). What came back goes first to a lend it is linked to (`repayment` or `deposit` link), then to the oldest open one. A repayment over what was lent lowers `open` but sits on no loan. |
| PUT | /people/{kind}/{id}/remind | `{currency, on: YYYY-MM-DD|null}` when to expect that balance back (or pay it); stored as settings `remind.{kind}.{id}.{cur}`; null clears. Returns the lending view. |
| GET | /review/merchants | `{items: [{merchant, count, direction, totals, last_day, category, account_name, txn_ids}], count}` the to-review rows grouped by shop |
| POST | /review/merchant | `{merchant, category?, purpose?, person?}` → `{merchant, updated, left}`; sorts every to-review row of that shop and saves a merchant rule so new ones follow |
## Implementation notes (core: auth, households, ledger, ingest)
Additions and decisions beyond the tables above; the UI may rely on them.
- **Auth**: `POST /auth/login` also accepts `invite` (an existing user joins that household). Wrong `current` on
  `POST /auth/password` → 403 (not 401, so the UI doesn't think it was signed out). Passwords 8–200 chars.
  Signup with `invite` does not require the invite's email to match.
- **Reset/invite/MCP links** carry `<row id>.<hmac>`; only sha256 is stored. Reset links are never shown to anyone but
  the mailbox (owners used to see them, which let an owner take over a member's account). Without mail,
  `POST /members/{id}/reset-code` (owner only, member's account in no other household) → 201 `{code, expires_minutes}`:
  a one-time 12-character code shown once; the member types it at `/reset` (`POST /auth/reset {token: code, password}`,
  dashes and case ignored). `GET /households/current` has `mail: bool`. `invites`
  (with `link`) are listed to owners/admins only (empty list for others).
- **Members**: `POST /members` with `email` returns Member + `invite` (Invite with `link`); `PATCH /members/{id}` with
  `email` invites a login-less member. Owner can't be removed or re-roled; removing a member revokes their phones.
- **Devices**: `POST /devices` → 201. `GET /mcp-key` → `{url}` or `{url: null}` (a GET never makes a key); POST makes or rotates it (old URL stops working; viewers can't), DELETE revokes. MCP tools are GET-only: no write tools, and `call_route` refuses other methods.
- **Accounts**: POST/PATCH fields `kind, name, currency, institution, country, last4, visibility, owner_member_id,
  credit_limit_minor, opening_balance_minor, opening_as_of, due_day, statement_day, rate_bp`; PATCH also `archived`
  (bool). `GET /accounts?archived=1` includes archived. Balance sign: negative = owed (cards). `balance` is the last
  balance an SMS/statement stated, else opening + movements since `opening_as_of`, else null. A card's "Avl limit" SMS
  sets a balance only once `credit_limit_minor` is known.
- **Transactions**: `next_before` is an opaque cursor. Detail `links: [{id, kind, other_txn_id, role: from|to, set_by}]`,
  `splits: [{id, member_id, contact_id, name, share: Money, settled}]`, `claim: {id, name, status}|null`.
  Purposes also include `refund` and `ignore`. Unlinking a transfer re-guesses both sides without pairing and pins it.
- **Review**: items with confidence < 0.7 that the user hasn't set (classify.REVIEW_BELOW), lowest first, 100 max.
- **Settle**: returns `{ok, person: <People item>}`. Splits are marked settled; lend/repaid/borrow/repay movements
  recorded before the settle time stop counting (settings key `settled.<kind>.<id>.<CUR>`).
- **People**: `support_month` = this (UTC) month's `support` debits for that member; `support_plan` from active
  `support` commitments with `for_member_id` (amount / cycle_months). One Money, in the biggest currency.
- **Ingest**: `POST /ingest/statement` → 201. Outcomes in `/ingest/log`: `stored`, `duplicate` (not logged again),
  `already in a statement`, `card statement` (updates/creates the credit_card account's owed balance and due day),
  `pay later plan` (creates a `bnpl` liability), `skipped: security code` (body not kept), `skipped: advert`,
  `not a transaction`. Accounts are auto-created from sender + last 4 (`institution ••1234`).
- **Classification** sets `txn_meta.commitment_id/liability_id/asset_id`; it does not write `commitment_payments`
  (plan.py derives paid status). Schema addition: `migrations/002_core.sql` (`mcp_keys`).
- **For plan/insights/mcp** (Python): `classify.reclassify(hh, txn_ids=None)`, `classify.save_meta(hh, txn_id, meta, set_by)`,
  `ledger.visible_txns(hh, member_id, where='', order=..., limit=None, **params)` + `ledger.txn_views(hh, rows)` → Txn,
  `ledger.get_txn(hh, member_id, id)`, `ledger.account_views(hh, member_id)`, `households.people(hh, db)`,
  `households.balances(hh)`, `households.person_of(req, {kind,id})`, `auth.mcp_user(key, db=None)`, `api/valid.py` checks.

## Implementation notes (plan, insights, MCP)
Additions and decisions beyond the tables above (all additive unless marked). Math stays in `engine.py`; `api/insights.load()`
turns v3 rows into engine shapes once per request.
- **Liability** adds `opening_balance, as_of, member_id, match_pattern, closed, payments: [{txn_id, day, amount, interest, principal}]`.
  Outstanding = opening − principal of payments after `as_of` (payments: `txn_meta.liability_id`, else debit merchant text contains
  `match_pattern`). Each payment pays `outstanding × rate/12` interest first; **that interest counts as spending** (purpose `fee`,
  category *Fees & interest*) in insights. A `credit_card`/`bnpl` with `account_id` follows that account's debits/credits instead.
  List adds `emi_total`, `outstanding_total` (base currency). PATCH `{closed: bool}`; DELETE removes it (and unlinks txn_meta).
  `principal_minor` defaults opening; `opening_balance_minor` defaults principal; `as_of` defaults today.
- **Commitment** adds `my_share` (amount − shares); list adds `monthly_total` (my share / cycle, base). DELETE = soft (`ended_at`).
  Status comes from matched debits (`txn_meta.commitment_id` or `match_pattern`, up to 15 days early) and from
  `POST /paid` marks without a sharer payer (a mark counts for the cycle that was due). `POST /paid` with a `payer` contact
  that isn't a sharer → 400; a member payer who isn't a sharer counts as paying the whole thing. `paid_this_cycle`: a sharer's
  mark since the cycle start, or a credit from that person ≥ 90% of their share. Sharers' shares are excluded from my spending.
- **Fund**: commitment funds (cycle > 1) are created/updated/closed automatically; target = my share, `due_on` follows the
  commitment's next due, `saved` counts only moves in the current cycle. `POST /move` accepts negative amounts, optional
  `txn_id`, `on_day`. List adds `monthly_total`. DELETE = soft (`closed_at`).
- **Asset**: `paid` = `details.paid_cash_minor` (paid before tracking) + debits with `txn_meta.asset_id` or `match_pattern`
  + paid milestones; `financed` = linked liability principal; `remaining` = cost − paid − financed. Milestone:
  `{id, name, due_on, amount, paid, paid_on, paid_txn_id}`; `next_milestone` = first unpaid. Running costs = average of the last
  3 full months of `/costs`-tagged txns; `my_monthly_cost` subtracts sharers' `share_pct` per type (`'*'` = all types) and adds
  the EMI. Sharers' parts of tagged costs are excluded from my spending. Adds `value_as_of, match_pattern`. DELETE = soft (`sold_at`).
- **Claim** adds `suggestion: {txn_id, day, amount}|null` (an unlinked credit for the outstanding amount ±1%, within 90 days of
  the last item) and `reimbursement_txn_ids`. `POST /claims` accepts `txn_ids` (status defaults `submitted` with items, else
  `draft`). `POST /paid` without `txn_id` uses the suggestion, else just marks it paid. Expected = sum of items (no stored
  expected). DELETE removes the claim and re-classifies its items.
- **Settings** PUT accepts `salary_minor` + `salary_currency`, or `salary` as Money|null.
- **Insights**: month adds `other_out` (EMIs, lending, assets, saving). Lookahead adds `extra_to_debt`; `debt_strategy` and
  `extra_to_debt_minor` from settings drive the debt-free simulation (default: average free money, avalanche). Whatif `pay=emi`
  takes `months` (default 12) and `rate_bp` (default 0 = no-cost EMI). Advice adds `note` (guidance, not financial advice);
  emergency cushion = balances of bank/wallet/cash accounts. Home `alerts[].link` are UI paths (`/plan/commitments/{id}`,
  `/plan/claims/{id}`, `/plan/lookahead`). `review_count`: no meaning yet, or rule-set with confidence < 0.6.
- **FX**: one `fx_rates` row per day (SAR→INR) from `server.inr_per_sar()`, else the last stored, else 24.9. `engine.conv`
  only knows SAR/INR/USD: any other currency converts as if INR (a known limit; matters for AED/GBP trips).
- Other members' `private` accounts are left out of every plan/insights number.
- **Trips**: Trip adds `currency` (from `country`: ISO-2 or name, e.g. `IN`/`India`; else base); `totals` are Money in the trip
  currency and `totals_base` the same keys in base currency. The window match is computed (not stored); `trip_txns` holds explicit
  tags (any txn can be tagged in). Being in a claim always wins (`claimed`). `missed` and tagged `claimed` expenses are excluded
  from spending but are not added to `owed_to_you.claims` (only real claims are). `POST /trips/{id}/claim` → 201 Claim; 400 when
  nothing is left. Migration: `004_trips.sql`.
- **Partial claims** (2026-11-23, migration `005_claim_amounts.sql`): `claim_items.claimed_minor` + `claimed_currency` (NULL = the whole
  transaction). The claim import stores each matched row's claimed amount; manual adds keep NULL. The covered part is converted to the
  txn's currency and capped at its amount. Trip `totals.claimed` = what claims cover; `burden` = spent − claimed (personal, missed,
  unreviewed and the unclaimed part of claimed bills); `personal/missed/unreviewed` = those expenses' amounts; `total` = `spent`.
  Per expense `claimed`/`burden` are in the txn's currency, `*_trip` in the trip's. A claim's `expected` sums the covered parts, and
  the uncovered part of a claimed bill counts as spending (`spend`) in insights.
- **Claim import** → `{claim: Claim|null, matched: [{row, day, description, amount, claimed, txn_id}], unmatched: [same without
  txn_id]}`; 201 when a claim was made, else 200; 422 unreadable/no header. Also takes `.xls` and `.csv`. Header row found in the
  first 20 rows by words (date/day, desc/detail/merchant…, curr/ccy, amount/total/cost…, claim/approved/reimburs); the claimed
  column is stored per item (see Partial claims). With `trip_id` only that trip's expenses are candidates; matched txns already in a claim are skipped.
- **MCP** tools call the same route handlers in-process as the key's member (`admin` routes still checked);
  `search_transactions` = `GET /transactions?q=`.

## Construction loans, salary history, missed EMIs, shared vehicle costs (added 2026-11-23; migration 006_loans_salary.sql)
| Method | Path | Body → Response |
|---|---|---|
| POST/PATCH | /assets/{id}/milestones[/{mid}] | adds `liability_id`, `disbursed_on` (a tranche paid by the bank). `disbursed_on` without `liability_id` uses the milestone's, else the asset's loan; 400 when there is none. `disbursed_on: ""` undoes it. Pay it yourself with `paid_on` / `paid_txn_id` as before. |
| POST/PATCH | /liabilities[/{id}] | adds `emi_from` (day full EMIs start; construction loans) |
| GET/POST | /salary | GET → `{items: [SalaryEntry] (newest month first), month, expected_this_month: Money}`; POST `{from_month: YYYY-MM, amount_minor, currency, kind?: base|arrears|bonus (default base), member_id? (default you), note?}` → 201 SalaryEntry |
| DELETE | /salary/{id} | → `{id, deleted}` |
| GET | /alerts | → `{items: [Alert]}` (the same list as `/insights/home` `alerts`) |

SalaryEntry: `{id, member_id, member_name, from_month, amount: Money, kind, note}`.
- **Expected income** (month view, look-ahead, what-if, advice): per month, each member's latest `base` entry with `from_month` ≤ that
  month, summed, plus `arrears`/`bonus` entries whose `from_month` is that month (paid once). No base entry yet → the old
  `settings.salary`, else the salary-credit median (unchanged). Math: `engine.salary_in` / `engine.expected_income`.
- **Construction loan**: a liability that any milestone names in `liability_id`. Outstanding = disbursed tranches (on or before today)
  − principal repaid; every linked payment counts (not only after `as_of`), each paying `balance × rate/12` interest first
  (`engine.loan_walk`), so a pre-EMI payment repays nothing. Liability adds `emi_from` and `construction: {sanctioned, disbursed,
  undisbursed, pre_emi, monthly (pre-EMI before emi_from, else EMI), phase: pre_emi|emi, emi_from, tranches: [{milestone_id, asset_id,
  name, day, amount, future}]}|null`; `paid_pct` is of what was disbursed. Look-ahead counts today's pre-EMI until `emi_from`, then the EMI.
- **Missed EMI alert** (`level: bad`, adds `liability_id`, `month`): an open `loan` with an EMI (or pre-EMI) and outstanding > 0 whose
  due date (due_day, 0 = month end) in the last 3 months is after `as_of`, 3+ days past, with no linked payment that month.
- **Bounce charges**: debit text with bounce / dishonour / insufficient funds / ECS·ACH·NACH·SI·cheque·EMI·mandate return (or RTN)
  *and* a charge word (charge, chg, fee, penal) → purpose `fee`, *Fees & interest*, before loan/commitment rules. A returned EMI
  without a charge word is left alone.
- **Asset** adds `costs: [{txn_id, day, merchant, cost_type, amount}]` (all `/costs`-tagged txns, newest first), `cost_totals: {type: Money}`,
  `cost_total`, `sharer_totals: [{member_id, contact_id, name, amount}]` (each sharer's share_pct of matching types, `'*'` all),
  `my_cost_total`; milestones add `liability_id`, `disbursed_on` (`paid` is true for a disbursed one; `next_milestone` skips them).
- Accounts: the web add sheet now sends an explicit `country`; edit/archive use the existing PATCH.

## Asset pages (feat-asset-pages)

No migration: everything lives in `assets.details` (JSON) and the `settings` table.
- **PATCH /assets/{id}** now **merges** `details` into the stored ones; a key sent as `null` is removed. Checked keys (400 otherwise):
  `market_value {minor, as_of, source?}`, `disposal {status sold|written_off, on, proceeds_minor, note?}`, `area_sqft`, `depreciation_pct` (0–100,
  default 15), `bought_on`, `builder`, `photo_url` (https only), `paid_cash_minor`. Other keys stay free-form labels (text or number).
- **Asset** adds `status` (owned|sold|written_off; `disposal` set), `under_construction` (a property with unpaid stages or a loan in pre-EMI),
  `valuation {value, as_of, basis market|depreciation|recorded|cost|sold|written_off, note, depreciation_pct, bought_on}`,
  `funding {own, loan, interest, cost_to_date, own_sources: [{name, amount}]}` (own = stages you paid + tagged payments + paid_cash, by account;
  loan = disbursed tranches, or the linked loan's principal capped at the price when there are none; interest = the loan's payments' interest),
  `verdict {cost, gain, fd_gain, edge, net_cost, annual_pct, fd_rate_bp, provisional, tone good|warn|bad|info, text, assumptions[]}` from
  `engine.asset_verdict`. `value` follows `valuation` (disposal proceeds > market_value > vehicle depreciation > value_minor > cost).
- **Settings** add `fd_rates_bp: {CUR: bp}` (default `{INR: 700, SAR: 500}`; other currencies 500): the verdict's FD yardstick.
- Web: Assets is a top-level tab at `/assets` (`/more/assets[/id]` redirect). Home alert links for a property's loan use `/assets/{id}`.
## Rent pots (added 2026-11-23; migration 007_rent_pot.sql, `api/plan.py`, math in `engine.pot`)
A fund with a tenant: rent from a tenant (a contact) fills it, groceries tagged to it draw it down, and it is shared with co-owners.
| Method | Path | Shape |
|---|---|---|
| POST/PATCH | /funds[/{id}] | add `rent: {tenant: {contact_id} | {name, email?, phone?}, amount_minor, from: day, match_pattern? (default the tenant's name), shares: [{member_id|contact_id, share_pct 1-99}]}`; target/due default to 0/from. Re-runs the classifier so matching past credits are tagged |
| GET | /funds[/{id}] | Fund gains `pot: {tenant: {id, name}, rent, rent_from, match_pattern, received, spent, balance, from_pocket, mine: {share_pct, part}, shares: [{member_id, contact_id, name, share_pct, part, owes_you}], pending_months: [YYYY-MM], rent_due, waived_months}` (Money values; `owes_you` + they owe you, - you owe them); `saved` = balance |
| POST | /funds/{id}/months | `{month: YYYY-MM, status: received|waived|due}` → Fund. received adds a fund move of one month's rent; due undoes either |
| POST | /contacts/{id}/invite | emails a sign-up link (own household; they see shared balances under /shared by this email) → `{email, link, sent}` |
| GET | /accounts | also `recent_ids`: accounts this member used, most recent first |

- Money in: credits tagged `txn_meta.fund_id` (the classifier tags credits whose text has `match_pattern`, same currency) plus manual fund moves. Out: tagged debits.
- Month by month: a month's money in pays that month's groceries, surplus carries on; a shortfall was paid by the household, so each co-owner owes `share_pct` of it and the pot restarts at 0.
- That owed amount is added to `balances()` (People, /shared, settle) and `people_totals`; nothing is written as splits, so it is counted once. Settling up stores what was owed then (`settings` key `settled.pot.{fund}.{person}`); later changes show as the difference, either way.
- A month from `rent_from` (once its day has come) with no money in and not waived is pending; `rent_due` = pending × rent, also on the tenant in /people (`rent_due`).
- Month insights count only the household's part: co-owners' pct of a tagged spend is `theirs_minor`, and of tagged rent is taken off the income.

## Feature gaps (feat-gaps, 2026-11-23; migration 009_shared_loans_borrowers.sql)
**Balances, once, in `households.balances()`** (People, /shared, settle-up and Home's `owed_*.people` via `insights.people_totals`, which now reuses it):
- `plan.shared_costs()`: each asset sharer's `share_pct` of a tagged cost you paid (+). A cost a sharer paid for you (purpose `borrow` with them) puts the whole amount on them as before, and gives back every sharer's part, so you owe them only yours. Each commitment sharer's `share_minor` for every payment of it since the commitment was added (debits tagged to it, or "mark paid" by you without a transaction), less what the sharer marked paid (`/commitments/{id}/paid` with `payer`, unless its transaction is already a `repaid`). Left out: split transactions (splits say who owes), rent-pot transactions (the pot splits them) and asset costs of a commitment that has sharers.
- `plan.borrowed()`: spending on a card in a saved used-by range (below) is a `lend` to that contact.
- Settle-up cutoff is by the transaction's **day** in the household timezone (`after_settle`): older movements imported later stay settled; on the settle day itself only rows recorded after it count.
- /shared `lines` also list those shared-cost lines `{day, what, your_share}`.
- A split on a transaction in a rent pot, or putting a split transaction into a rent pot: **400** (the pot already splits it).

**Flat-rate loan** (Liability adds `profit_method` reducing|flat): POST/PATCH /liabilities take `profit_method`; a `flat` loan's interest is principal × rate ÷ 12 every month (Murabaha), in its schedule, payoff month and the debt plan. The debt plan and the look-ahead's debt-free month are one simulation (cards first, each card paid at least its minimum).

**Shared loan in someone else's name** (Liability adds `holder_contact_id`, `my_share_pct` 1-100, `shared`):
- POST/PATCH /liabilities take `holder_contact_id` (a contact) and `my_share_pct`. Enter the whole loan (principal, opening balance, EMI); `principal`, `opening_balance`, `outstanding`, `emi`, `paid_pct`, `payoff_month`, `emi_total` and the look-ahead use **your share**.
- `shared: {holder: {id, name}|null, loan_principal, loan_opening_balance, loan_emi: Money, sent_this_month: bool, sent_txn_id|null}` (null for an ordinary loan).
- Your part sent to the holder is matched as the loan's payment when not set by you: a debit whose text has the holder's name, same currency, between half and twice your EMI share, classified as plain spending. `match_pattern` and PATCH /transactions `liability_id` still work.

**Card used by someone else, as a rule**:
| GET | /accounts/{id}/used-by | `{items: [{id, account_id, person: {kind,id,name}, from, to, purpose: lend|support}]}` |
| POST | /accounts/{id}/used-by | `{person, from, to, purpose?}` saves the range and tags plain spending in it now → `{account_id, tagged, rule}`. Later rows in the window (imports, SMS) follow the rule at read time; fees, interest and card charges (purpose `fee`) and anything you set yourself stay yours |
| DELETE | /accounts/{id}/used-by/{rid} | removes it; what it tagged is classified again → `{id, deleted, untagged}` |

**Transactions**: PATCH /transactions/{id} takes `account_id` (an account you can see, 404 otherwise; null = cash). GET /transactions/{id} adds `trips: [{id, name, status}]`. POST /trips/{id}/tag takes `status: excluded` to take a transaction off a trip.

**What-if**: /insights/whatif adds `free_per_month: Money` (average free money over the next 12 months) and `recover_months` (ceil(amount / that), null when there is none).

**Places: car and rented home** (Asset):
- Every asset adds `costs[].paid_by` (name when a sharer paid it, purpose borrow), `costs[].auto`, `costs[].from_pot`, `cost_by_month: [{month, total, mine}]` (last 12) and `sharer_totals[].net_owes_you` (their part of what you paid, less your part of what they paid; split amounts where a cost is split).
- `kind: home` (a rented home): `verdict`, `valuation`, `funding` are null; adds `rent: [Commitment]` (commitments with its `asset_id`), `pot` (its rent pot from `details.fund_id`: pot fields + `fund_id`, `name`) and `auto_tag`. Pot spending shows as `groceries` costs (`from_pot`), split by the pot not by the sharers.
- `details.auto_tag: {currency?, country?, categories: {category: cost_type | {cost_type, from?}}, from?}` (a category's own `from` overrides the rule's): debits of plain spending in those categories, currency and account country (not in a pot, not tagged by hand) are the home's costs, applied at read time (`plan.asset_cost_rows`). A new home starts with SAR / SA / Rent & EMI → rent, Bills & Utilities → utilities, Telecom & Internet → internet, Groceries → groceries; edit or clear it with PATCH details.
- `details.photo`: an uploaded `data:image/jpeg|png|webp;base64,…` under 90 KB (people photos go to PATCH /members|/contacts `photo`).

### Lending tracker: marking a row (no new endpoint)
PATCH /transactions/{id} with a person:
- lent → `{purpose: 'lend', person}`; returned → `{purpose: 'repaid', person}`, optionally POST /transactions/{id}/link `{to_txn_id: <the lend>, kind: 'repayment'}` to pay off that lend first.
- borrowed → `borrow`; paid back → `repay`.
- gift → `{purpose: 'spend', category: 'Gifts', person}`; paid for a service → `{purpose: 'spend', person}`. Spending, never owed.
Limits: a repayment in another currency is not matched to a lend; debt_free / extra_to_debt ignore people balances.
