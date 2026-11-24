# Schema changes the loader should know about

Notes for `loader/` (owned by the data-reload session). Every change below is additive: existing loader code keeps working.

| Migration | Change | What the loader may do |
|---|---|---|
| 013 | `liabilities.profit_method` TEXT NOT NULL DEFAULT 'reducing' (`reducing`\|`flat`) | Set `flat` for the Al Rajhi loan (flat-profit Murabaha), or PATCH /api/liabilities/{id} `{"profit_method": "flat"}` after a load. Untouched rows stay `reducing`. |
