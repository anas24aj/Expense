-- How a loan charges: 'reducing' (interest on what is still owed, the default) or 'flat' (a Murabaha / flat-rate loan:
-- the profit is principal × rate ÷ 12 every month for the whole term, however much is left).
ALTER TABLE liabilities ADD COLUMN profit_method TEXT NOT NULL DEFAULT 'reducing';
