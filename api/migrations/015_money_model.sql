-- Money model (docs/brain/ontology.md). Additive only: every new column has a default, nothing is rewritten.
-- origin: who wrote the meaning. '' = the app's own rules or a person in the app; 'import' = a loader set it from a
-- statement sheet. Import rows keep their purpose/category but stay open to transfer pairing and plan matching.
ALTER TABLE txn_meta ADD COLUMN origin TEXT NOT NULL DEFAULT '';
-- context: what the movement belongs to beyond its category (trip|event|project|claim|property|...), and its id or name.
ALTER TABLE txn_meta ADD COLUMN context_kind TEXT NOT NULL DEFAULT '';
ALTER TABLE txn_meta ADD COLUMN context_id TEXT;
-- The bank's own reference for the movement (UTR, RRN, transfer number): both legs of a transfer often carry it.
ALTER TABLE transactions ADD COLUMN bank_ref TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS transactions_bank_ref ON transactions (household_id, bank_ref);
-- confirmed = a transfer both sides agree on; suggested = a likely pair (amounts within 2%) waiting for a tap in Review.
ALTER TABLE txn_links ADD COLUMN status TEXT NOT NULL DEFAULT 'confirmed';
-- Dated instalments of a liability (Tabby/Tamara plans, fixed schedules). paid_txn_id is the payment that settled one.
CREATE TABLE IF NOT EXISTS liability_schedule (
  id TEXT PRIMARY KEY, household_id TEXT NOT NULL, liability_id TEXT NOT NULL, due_on TEXT NOT NULL,
  amount_minor BIGINT NOT NULL, paid_txn_id TEXT, created_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS liability_schedule_due ON liability_schedule (household_id, liability_id, due_on);
