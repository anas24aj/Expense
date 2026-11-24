# Schema changes the loader should know about

Notes for `loader/` (owned by the data-reload session). Every change below is additive: existing loader code keeps working.

| Migration | Change | What the loader may do |
|---|---|---|
| 013 | `liabilities.profit_method` TEXT NOT NULL DEFAULT 'reducing' (`reducing`\|`flat`) | Set `flat` for the Al Rajhi loan (flat-profit Murabaha), or PATCH /api/liabilities/{id} `{"profit_method": "flat"}` after a load. Untouched rows stay `reducing`. |
| 014 | `users.session_epoch` INTEGER NOT NULL DEFAULT 0 | Nothing. Signup is throttled to 5 per IP per 15 minutes, except from 127.0.0.1/::1 on SQLite or with no client IP, so `load.py` (SQLite, REMOTE_ADDR 127.0.0.1) is unaffected. |
| none (#15) | `txn_links.kind` may be `deposit`; `details.auto_tag.categories` values may be `{cost_type, from?}` as well as a plain cost_type string; `details.photo` on assets already exists | Nothing required: existing `app_edits.json` auto_tag rules (string values) stay valid. To mark a held-and-returned deposit, POST /api/transactions/{id}/link `{"to_txn_id": ..., "kind": "deposit"}`. |
| none (lending) | Settings keys `remind.{kind}.{id}.{cur}` (a YYYY-MM-DD) via PUT /api/people/{kind}/{id}/remind. New read-only GET /api/people/{kind}/{id}/lending; /insights/lookahead gains `people_open` and a per-month `people`. | Nothing required. Keep tagging `lend`/`repaid`/`borrow`/`repay` with the person as now. Tag a gift as purpose `spend`, category `Gifts`, with the person (never owed). To tie a return to one lend, POST /api/transactions/{id}/link `{"to_txn_id": <lend>, "kind": "repayment"}`; otherwise returns pay off the oldest lend first. |
| none (photos, #13) | No schema change: photos stay in `members.photo` / `contacts.photo` as data URLs. API reads now return `photo` as `/api/photo/{kind}/{id}?v=…` instead of the data URL. | Nothing required: PATCH still takes a data URL, and `export_edits.py` reads the columns directly. Anything that read the data URL from `/api/people` or `/households/current` must fetch the URL instead. |
