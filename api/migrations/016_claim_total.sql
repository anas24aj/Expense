-- A claim sheet's own "Total claimed" and its currency (set by the loader or by hand). When set, the claim expects this
-- total rather than the sum of the bank lines matched to it. Additive: both optional, nothing is rewritten.
ALTER TABLE claims ADD COLUMN total_minor BIGINT;
ALTER TABLE claims ADD COLUMN total_currency TEXT;
