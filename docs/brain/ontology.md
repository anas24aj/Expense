# Money ontology (A)

Every movement of money is one `transactions` row plus its meaning (`txn_meta`). On top of that meaning the API derives
six **tags**, returned as `tags` on every Txn (`api/ledger.py` `tags_of`). Activity filters and groups by each one
(GET /api/transactions `movement`, `category`, `country`, `account_id`, `person`, `context`).

| Tag | Values | Comes from |
|---|---|---|
| movement | `spend` · `income` · `transfer` · `people` · `debt` · `wealth` · `claim` · `ignore` | `txn_meta.purpose` (table below) |
| category → subcategory | the category tree in `data/categories.json` | `transactions.category`. A child or alias name gives `{category: parent, subcategory: name}`. |
| country | `SA`, `IN`, … | the account's country, else the currency's (SAR→SA, INR→IN) |
| account | `{id, name}` (bank ••last4) | `transactions.account_id`; none for cash |
| person | `{kind: member\|contact, id, name}` | `txn_meta.person_member_id` / `person_contact_id` |
| context | `{kind, id}`: `trip`, `event`, `project`, `claim`, `property`, … | `txn_meta.context_kind` / `context_id` (migration 015) |

## Movement

| movement | purposes | counts as |
|---|---|---|
| spend | spend, fee, support | money out that is gone (your share after splits) |
| income | income, refund, reimbursement | money in that is yours |
| transfer | transfer | between your own accounts, onto a card, **and Tabby/Tamara instalments** (the purchase was the spend) |
| people | lend, repaid, borrow, repay | owed between you and a person; never spending |
| debt | loan_payment | a loan EMI; the interest part is a loss |
| wealth | asset, saving | into a property, vehicle or investment (own money; the loan part comes from the lender) |
| claim | claim | spent for work, expected back about 30 days after the claim is submitted |
| ignore | ignore | left out of every total |

## Who wrote the meaning

`txn_meta.set_by` is `rule` (the classifier) or `user`. `txn_meta.origin` is `''` (the app or a person in it) or
`import` (a loader PATCHed it from a statement sheet). An import row keeps the loader's purpose and category, but:

- its transfer legs still pair with their other leg (`classify.reclassify`, POST /api/transfers/repair);
- loans, assets and commitments still match it in Plan (`insights.load`);
- confirming a recurring payment still ties it to the commitment.

A PATCH without `origin` is the owner's own correction and clears it.

## Transfers

A transfer is two legs joined by `txn_links(kind='transfer')`. A link is `confirmed`, or `suggested` when the
amounts differ by up to 2% (a fee or an FX spread): suggested pairs wait in Review as "possible transfer". Legs are
paired by, in order: the same bank reference (`transactions.bank_ref`); the exact amount within 1 day (two SMS) or 4
days (statements); SAR→INR within ±3% of that day's rate (`fx_rates`). Money flow draws every own account as its own
node and a remittance in both currencies; legs with no other side are listed as Unpaired with a Pair button.

## Expected money

Per month and currency (Plan, `plan_months`, `cash_vs_due`):
- **in** = salary + claims (submitted date + 30 days) + money people owe you, counted only once you set a pay-back date;
- **out** = commitments, EMIs, card statements, pay-later instalments, money you owe with a date, pot transfers;
- **net** = in − out.
