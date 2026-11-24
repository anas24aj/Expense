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

    def test_tags_filter_and_group(self):
        """Every Txn carries the six ontology tags; Activity filters by each."""
        hdfc = self.acct('bank', 'HDFC', 'INR', 'IN', 0)
        cafe = self.on(self.bank, 30_00, 'debit', 'Cafe', self.day(1))
        self.ok('PATCH', f'/transactions/{cafe}', {'category': 'Dining', 'person': {'kind': 'contact', 'id': self.ali}})  # an alias of Food
        rent = self.on(hdfc, 15000_00, 'debit', 'Rent', self.day(2), 'INR')
        self.ok('PATCH', f'/transactions/{rent}', {'category': 'Rent & EMI', 'context_kind': 'property', 'context_id': 'flat'})
        lent = self.on(self.bank, 500_00, 'debit', 'To Omar', self.day(3), purpose='lend', person={'kind': 'contact', 'id': self.omar})
        tags = {t['id']: t['tags'] for t in self.ok('GET', '/transactions')['items']}
        self.assertEqual(tags[cafe], {'movement': 'spend', 'category': 'Food', 'subcategory': 'Dining', 'country': 'SA',
                                      'account': {'id': self.bank, 'name': 'Al Rajhi'}, 'person': {'kind': 'contact', 'id': self.ali, 'name': 'Ali'},
                                      'context': None})
        self.assertEqual((tags[rent]['country'], tags[rent]['context']), ('IN', {'kind': 'property', 'id': 'flat'}))
        self.assertEqual(tags[lent]['movement'], 'people')
        ids = lambda **q: {t['id'] for t in self.ok('GET', '/transactions', query='&'.join(f'{k}={v}' for k, v in q.items()))['items']}
        self.assertEqual(ids(movement='people'), {lent})
        self.assertEqual(ids(category='Food'), {cafe})
        self.assertEqual(ids(country='IN'), {rent})
        self.assertEqual(ids(person=f'contact:{self.ali}'), {cafe})
        self.assertEqual(ids(context='property'), {rent})
        self.assertEqual(ids(context='property:nope'), set())
        self.assertEqual(self.call('GET', '/api/transactions', query='movement=nope')[0], 400)

    def test_transfer_repair(self):
        """POST /transfers/repair pairs unpaired transfer legs: exact amounts confirmed, within 2% suggested (shown for
        Review), a dry run writes nothing, a rerun adds nothing; Money moved lists the rest as Unpaired."""
        snb = self.acct('bank', 'SNB', 'SAR', 'SA', 0)
        tr = dict(purpose='transfer', category='Own transfer')
        a = self.stmt(self.bank, 1000_00, 'debit', 'Out A', self.day(5), **tr)
        b = self.stmt(snb, 1000_00, 'credit', 'In A', self.day(3), **tr)
        c = self.stmt(self.bank, 500_00, 'debit', 'Out B', self.day(4), **tr)
        d = self.stmt(snb, 495_00, 'credit', 'In B', self.day(4), **tr)  # a 1% fee came off
        e = self.stmt(self.bank, 300_00, 'debit', 'Out C', self.day(2), **tr)  # no other side
        dry = self.ok('POST', '/transfers/repair', query='dry_run=1')
        self.assertEqual((dry['dry_run'], dry['confirmed'], dry['suggested']), (True, 1, 1))
        self.assertEqual(self.db.one('SELECT COUNT(*) AS n FROM txn_links')['n'], 0)
        got = self.ok('POST', '/transfers/repair')
        self.assertEqual((got['confirmed'], got['suggested']), (1, 1))
        links = {(l['from_txn'], l['to_txn']): l['status'] for l in self.db.run('SELECT * FROM txn_links')}
        self.assertEqual(links, {(a, b): 'confirmed', (c, d): 'suggested'})
        self.assertEqual(self.ok('POST', '/transfers/repair')['confirmed'], 0)  # rerun: nothing new
        sug = self.ok('GET', '/transfers/suggested')['items']
        self.assertEqual([(x['from']['id'], x['to']['id']) for x in sug], [(c, d)])
        mv = {g['key']: g for g in self.ok('GET', '/insights/movements', query='month=' + self.today[:7])['groups']}
        self.assertEqual(sorted(x['txn_ids'][0] for x in mv['unpaired']['items']), sorted([c, d, e]))
        self.assertEqual(mv['own']['items'][0]['txn_ids'], [a])
        # tap Pair on the suggestion: the pair is confirmed and leaves Unpaired
        self.ok('POST', f'/transactions/{c}/link', {'to_txn_id': d, 'kind': 'transfer'})
        self.assertEqual(self.db.one('SELECT status FROM txn_links WHERE from_txn = :c', c=c)['status'], 'confirmed')
        mv = {g['key']: g for g in self.ok('GET', '/insights/movements', query='month=' + self.today[:7])['groups']}
        self.assertEqual([x['txn_ids'][0] for x in mv['unpaired']['items']], [e])

    def test_sms_pairing(self):
        """A transfer's two SMS pair whichever arrives first: by the bank reference (no transfer words needed), and a
        remittance only within 3% of that day's rate."""
        from datetime import datetime
        from api import ingest
        at = self.today + 'T{}:00+03:00'
        sms = lambda sender, body, hhmm: ingest.ingest_sms(self.hh(), sender, body, datetime.fromisoformat(at.format(hhmm)), member_id=self.member['id'])[2]
        inn = sms('SNB', 'SAR 2,000.00 credited to A/c XX4444. Ref 998877665544', '10:00')  # the credit lands first
        out = sms('AlRajhiBank', 'SAR 2,000.00 debited from A/c XX5678. Ref 998877665544', '10:02')
        self.assertEqual(self.db.one('SELECT bank_ref FROM transactions WHERE id = :t', t=out)['bank_ref'], '998877665544')
        link = self.db.one("SELECT * FROM txn_links WHERE kind = 'transfer'")
        self.assertEqual((link['from_txn'], link['to_txn'], link['status']), (out, inn, 'confirmed'))
        self.assertEqual({self.meta(t)['purpose'] for t in (inn, out)}, {'transfer'})
        # SAR -> INR at the stored rate of 25: 24.5 (2% off) pairs, 23 (8% off) does not, though FX_RATIO would allow it
        far = sms('HDFCBK', 'INR 46,000.00 credited to A/c XX7777 by transfer', '11:00')
        sent = sms('AlRajhiBank', 'SAR 2,000.00 debited from A/c XX5678 for international transfer', '11:05')
        self.assertIsNone(self.db.one('SELECT id FROM txn_links WHERE from_txn = :s', s=sent))
        near = sms('HDFCBK', 'INR 49,000.00 credited to A/c XX7777 by transfer', '11:30')
        self.assertEqual(self.db.one('SELECT to_txn FROM txn_links WHERE from_txn = :s', s=sent)['to_txn'], near)
        self.assertIsNone(self.db.one('SELECT id FROM txn_links WHERE to_txn = :f', f=far))


    def test_pay_later_schedule(self):
        """A Tabby/Tamara plan has dated instalments: Plan shows each in its month, and paying one is a transfer that
        ticks it off (the purchase was the spend)."""
        from datetime import datetime
        from api import ingest
        bought = self.day(40)
        ingest.ingest_sms(self.hh(), 'Tabby', 'Split in 4 payment confirmation: Store: Jarir Order: 400.00 SAR',
                          datetime.fromisoformat(bought + 'T12:00:00+03:00'), member_id=self.member['id'])
        l = self.db.one("SELECT * FROM liabilities WHERE kind = 'bnpl'")
        rows = self.db.run('SELECT due_on, amount_minor FROM liability_schedule WHERE liability_id = :l ORDER BY due_on', l=l['id'])
        from engine import add_months
        self.assertEqual([(r['due_on'], r['amount_minor']) for r in rows], [(add_months(bought, k), 100_00) for k in (1, 2, 3)])
        self.assertEqual(l['end_on'], add_months(bought, 3))
        paid = self.on(self.bank, 100_00, 'debit', 'TABBY instalment', add_months(bought, 1))
        classify.reclassify(self.hh())
        self.assertEqual((self.meta(paid)['purpose'], self.meta(paid)['liability_id']), ('transfer', l['id']))
        months = self.ok('GET', '/insights/plan', query='months=3')['months']
        bnpl = {m['month']: [(x['day'], x['amount']['minor'], x['paid']) for x in m['lines'] if x['kind'] == 'bnpl'] for m in months}
        for m, got in bnpl.items():
            want = [(d, 100_00, d == add_months(bought, 1)) for d in (add_months(bought, k) for k in (1, 2, 3)) if d[:7] == m]
            self.assertEqual(got, want)
        self.assertTrue(any(bnpl.values()))
        self.assertEqual(self.db.one("SELECT COUNT(*) AS n FROM liability_schedule")['n'], 3)


    def test_property_money(self):
        """A property shows own money paid (its 'Home purchase' rows by asset_id or its match rule, in its currency),
        what the loan funds and what is still due."""
        hdfc = self.acct('bank', 'HDFC', 'INR', 'IN', 0)
        loan = self.ok('POST', '/liabilities', {'kind': 'loan', 'name': 'Home loan', 'currency': 'INR', 'principal_minor': 30_00_000_00,
                                                'opening_balance_minor': 30_00_000_00, 'as_of': self.day(60), 'rate_bp': 850, 'emi_minor': 30000_00})
        flat = self.ok('POST', '/assets', {'kind': 'property', 'name': 'Flat', 'currency': 'INR', 'cost_minor': 50_00_000_00,
                                           'liability_id': loan['id'], 'match_pattern': 'home purchase'})
        self.stmt(hdfc, 5_00_000_00, 'debit', 'NEFT Builder', self.day(20), 'INR', purpose='spend', category='Home purchase')  # by the rule
        self.stmt(self.bank, 2000_00, 'debit', 'Transfer 9520', self.day(10), purpose='asset', asset_id=flat['id'])  # SAR, tagged
        self.stmt(hdfc, 900_00, 'debit', 'Groceries', self.day(5), 'INR', purpose='spend', category='Groceries')  # not the flat's
        a = self.ok('GET', f'/assets/{flat["id"]}')
        a = a.get('asset', a)
        own = 5_00_000_00 + 2000_00 * 25
        self.assertEqual((a['paid']['minor'], a['financed']['minor'], a['remaining']['minor']), (own, 30_00_000_00, 50_00_000_00 - own - 30_00_000_00))


    def test_burden_and_confirm(self):
        """Plan's monthly burden: your share by category, then country; confirming a found recurring payment ties its
        payments (import rows too) to it in one tap."""
        c = lambda **b: self.ok('POST', '/commitments', {'next_due': self.today, 'cycle_months': 1, **b})
        c(name='Flat rent', kind='rent', amount_minor=3000_00, currency='SAR', country='SA', shares=[{'contact_id': self.ali, 'share_minor': 1000_00}])
        c(name='School fees', kind='school', amount_minor=60000_00, currency='INR', country='IN', cycle_months=6)
        self.ok('POST', '/liabilities', {'kind': 'loan', 'name': 'Home loan', 'currency': 'INR', 'principal_minor': 20_00_000_00,
                                         'opening_balance_minor': 20_00_000_00, 'as_of': self.day(30), 'rate_bp': 850, 'emi_minor': 30000_00})
        b = self.ok('GET', '/insights/plan')['burden']
        got = {x['category']: {k['country']: (k['amount']['minor'], k['amount']['currency']) for k in x['countries']} for x in b['items']}
        self.assertEqual(got, {'Rent & EMI': {'SA': (2000_00, 'SAR'), 'IN': (30000_00, 'INR')}, 'Education': {'IN': (10000_00, 'INR')}})
        self.assertEqual(b['total']['minor'], 2000_00 + (30000_00 + 10000_00) // 25)
        # one tap: the suggestion's payments, a loader row among them, get its commitment_id and keep the loader's meaning
        rows = [self.stmt(self.bank, 55_00, 'debit', 'SHAHID VIP', self.day(k), purpose='spend', category='Subscriptions') for k in (62, 31, 1)]
        sugg = next(s for s in self.ok('GET', '/commitments/detect')['items'] if s['match_pattern'] == 'shahid vip')
        self.assertEqual(sorted(sugg['evidence_txn_ids']), sorted(rows))
        new = c(name=sugg['name'], kind=sugg['kind'], amount_minor=sugg['amount']['minor'], currency='SAR', next_due=sugg['next_due'],
                match_pattern=sugg['match_pattern'], evidence_txn_ids=sugg['evidence_txn_ids'])
        self.assertEqual({(self.meta(t)['commitment_id'], self.meta(t)['origin'], self.meta(t)['purpose']) for t in rows}, {(new['id'], 'import', 'spend')})
        self.assertEqual(self.call('POST', '/api/commitments', {'name': 'x', 'kind': 'bill', 'amount_minor': 1, 'currency': 'SAR',
                                                                 'next_due': self.today, 'evidence_txn_ids': 'nope'})[0], 400)


    def test_expected_money(self):
        """Expected in = salary + claims (submitted + 30 days) + people who owe you once a pay-back date is set; net = in − out,
        per month and per currency, in the plan and in cash vs due."""
        from datetime import date, timedelta
        hotel = self.txn(400_00, 'debit', 'HILTON JEDDAH', self.day(10))
        claim = self.ok('POST', '/claims', {'name': 'Jeddah trip', 'payer': 'Employer', 'txn_ids': [hotel], 'submitted_on': self.day(10)})
        lend = lambda k, who: self.ok('PATCH', f'/transactions/{self.txn(k, "debit", "Transfer", self.day(5))}',
                                      {'purpose': 'lend', 'person': {'kind': 'contact', 'id': who}})
        lend(300_00, self.ali)
        lend(200_00, self.omar)  # no pay-back date: not expected
        due = (date.fromisoformat(self.today) + timedelta(days=12)).isoformat()
        self.ok('PUT', f'/people/contact/{self.ali}/remind', {'currency': 'SAR', 'on': due})
        months = self.ok('GET', '/insights/plan')['months']
        got = sorted((x['kind'], x['amount']['minor'], x['day'], pm['month']) for pm in months for x in pm['expected_in'])
        cday = (date.fromisoformat(self.day(10)) + timedelta(days=30)).isoformat()
        self.assertEqual(got, sorted([('claim', 400_00, cday, cday[:7]), ('person', 300_00, due, due[:7])]))
        self.assertEqual(claim['status'], 'submitted')
        for pm in months:
            extra = sum(x['base']['minor'] for x in pm['expected_in'])
            self.assertEqual((pm['in']['minor'], pm['net']['minor']), (pm['income']['minor'] + extra, pm['income']['minor'] + extra - pm['out']['minor']))
            sar = next((c for c in pm['by_currency'] if c['currency'] == 'SAR'), None) or {'net': M(0), 'in': M(0), 'out': M(0), 'income': M(0)}
            self.assertEqual(sar['net']['minor'], sar['in']['minor'] - sar['out']['minor'])
            self.assertEqual(sar['in']['minor'] - sar['income']['minor'], sum(x['amount']['minor'] for x in pm['expected_in']))
        sa = next(c for c in self.ok('GET', '/insights/home')['countries'] if c['country'] == 'SA')
        self.assertEqual(sa['expected_in']['minor'], 300_00 + (400_00 if cday <= (date.fromisoformat(self.today) + timedelta(days=30)).isoformat() else 0))
        self.assertEqual(sa['net']['minor'], sa['cash']['minor'] + sa['expected_in']['minor'] - sa['due']['minor'])


    def test_claim_sheet_total(self):
        """A claim expects its sheet's "Total claimed" (in that currency) minus what came back, due 30 days after submitting;
        without one it sums its items in their most common currency, not the first item's."""
        from datetime import date, timedelta
        inr = self.txn(2500_00, 'debit', 'TAXI MUMBAI', self.day(20), currency='INR')
        sar = [self.txn(k, 'debit', 'HILTON DOHA', self.day(19)) for k in (300_00, 200_00)]
        c = self.ok('POST', '/claims', {'name': 'Doha', 'payer': 'Employer', 'txn_ids': [inr] + sar, 'submitted_on': self.day(10)})
        self.assertEqual(c['expected'], M(500_00 + 100_00))  # items in SAR, the most common currency (INR 2,500 = SAR 100)
        self.ok('PATCH', f"/claims/{c['id']}", {'total_minor': 650_00, 'total_currency': 'SAR'})
        self.assertEqual(self.ok('GET', f"/claims/{c['id']}")['expected'], M(650_00))
        part = self.ok('POST', f"/claims/{c['id']}/paid", {'txn_id': self.txn(150_00, 'credit', 'EMPLOYER REIMB', self.day(2))})
        self.assertEqual((part['status'], part['received']), ('partly', M(150_00)))
        day = (date.fromisoformat(self.day(10)) + timedelta(days=30)).isoformat()
        got = [(x['amount'], x['day']) for pm in self.ok('GET', '/insights/plan')['months'] for x in pm['expected_in'] if x['kind'] == 'claim']
        self.assertEqual(got, [(M(500_00), day)])  # 650 − 150 back
        self.assertEqual(self.call('PATCH', f"/api/claims/{c['id']}", {'total_minor': 'lots'})[0], 400)


for _name in [k for k in vars(test_v3_plan.PlanTest) if k.startswith('test_')]:  # the harness only
    setattr(MoneyModelTest, _name, None)
