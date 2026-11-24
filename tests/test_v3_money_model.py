"""The money model (docs/brain/ontology.md, migration 015): import rows that still pair and match, tags, transfer repair,
SMS pairing, pay-later schedules, property money, the monthly burden and expected money. Same harness as test_v3_plan."""
from api import classify
from api.db import Scoped
from tests import test_v3_overview, test_v3_plan

M = test_v3_overview.M


class MoneyModelTest(test_v3_plan.PlanTest):
    acct, on = test_v3_overview.OverviewTest.acct, test_v3_overview.OverviewTest.on  # helpers only

    def hh(self):
        return Scoped(self.db, self.hid)

    def meta(self, t):
        return self.db.one('SELECT * FROM txn_meta WHERE txn_id = :t', t=t)

    def stmt(self, account, minor, direction, merchant, day, currency='SAR', **patch):
        """A statement row the loader PATCHed (origin import unless patch says otherwise)."""
        t = self.on(account, minor, direction, merchant, day, currency)
        self.db.run("UPDATE transactions SET source = 'statement' WHERE id = :t", t=t)
        if patch:
            self.ok('PATCH', f'/transactions/{t}', {'origin': 'import', **patch})
        return t

    def day(self, k):
        from datetime import date, timedelta
        return (date.fromisoformat(self.today) - timedelta(days=k)).isoformat()

    def test_import_rows_still_pair(self):
        """A loader's transfer legs (set_by user, origin import) pair on reclassify; their meaning stays as loaded."""
        snb = self.acct('bank', 'SNB', 'SAR', 'SA', 0)
        out = self.stmt(self.bank, 2000_00, 'debit', 'Online 12345', self.day(3), purpose='transfer', category='Own transfer')
        inn = self.stmt(snb, 2000_00, 'credit', 'Incoming 998', self.day(1), purpose='transfer', category='Own transfer',
                        context_kind='trip', context_id='Riyadh Nov')
        self.assertEqual((self.meta(inn)['origin'], self.meta(inn)['context_kind'], self.meta(inn)['context_id']), ('import', 'trip', 'Riyadh Nov'))
        classify.reclassify(self.hh())
        link = self.db.one("SELECT * FROM txn_links WHERE kind = 'transfer'")
        self.assertEqual((link['from_txn'], link['to_txn'], link['status']), (out, inn, 'confirmed'))
        self.assertEqual((self.meta(out)['set_by'], self.meta(out)['origin']), ('user', 'import'))
        classify.reclassify(self.hh())  # rerun: no second link
        self.assertEqual(self.db.one('SELECT COUNT(*) AS n FROM txn_links')['n'], 1)
        # the owner's own correction (no origin) makes it theirs
        self.ok('PATCH', f'/transactions/{inn}', {'category': 'Own transfer'})
        self.assertEqual(self.meta(inn)['origin'], '')
        self.assertEqual(self.call('PATCH', f'/api/transactions/{inn}', {'origin': 'robot'})[0], 400)


for _name in [k for k in vars(test_v3_plan.PlanTest) if k.startswith('test_')]:  # the harness only
    setattr(MoneyModelTest, _name, None)
