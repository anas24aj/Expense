# Schema changes the loader should know about

Notes for `loader/` (owned by the data-reload session). Every change below is additive: existing loader code keeps working.

| Migration | Change | What the loader may do |
|---|---|---|
| 013 | `liabilities.profit_method` TEXT NOT NULL DEFAULT 'reducing' (`reducing`\|`flat`) | Set `flat` for the Al Rajhi loan (flat-profit Murabaha), or PATCH /api/liabilities/{id} `{"profit_method": "flat"}` after a load. Untouched rows stay `reducing`. |
| 014 | `users.session_epoch` INTEGER NOT NULL DEFAULT 0 | Nothing. Signup is throttled to 5 per IP per 15 minutes, except from 127.0.0.1/::1 on SQLite or with no client IP, so `load.py` (SQLite, REMOTE_ADDR 127.0.0.1) is unaffected. |
| none (#15) | `txn_links.kind` may be `deposit`; `details.auto_tag.categories` values may be `{cost_type, from?}` as well as a plain cost_type string; `details.photo` on assets already exists | Nothing required: existing `app_edits.json` auto_tag rules (string values) stay valid. To mark a held-and-returned deposit, POST /api/transactions/{id}/link `{"to_txn_id": ..., "kind": "deposit"}`. |
