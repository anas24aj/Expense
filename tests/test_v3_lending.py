"""Lending tracker: each lend matched to what came back (a linked repayment first, then oldest first), gifts never owed,
open balances (with a reminder date) in the look-ahead."""
import unittest

import engine
from tests import test_v3_plan
from tests.test_v3_plan import M


class LendingTest(test_v3_plan.PlanTest):
    def mark(self, t, purpose, who, **extra):
        return self.ok('PATCH', f'/transactions/{t}', {'purpose': purpose, 'person': {'kind': 'contact', 'id': who}, **extra})

    def test_lending_fifo_link_gift_borrow_and_lookahead(self):
        big, small = self.txn(1000_00, 'debit', 'Transfer Ali', '2026-10-01'), self.txn(500_00, 'debit', 'Transfer Ali', '2026-10-05')
        linked, fifo = self.txn(300_00, 'credit', 'Ali', '2026-10-10'), self.txn(800_00, 'credit', 'Ali', '2026-10-12')
        gift = self.txn(200_00, 'debit', 'Transfer Ali', '2026-10-15')
        for t in (big, small):
            self.mark(t, 'lend', self.ali)
        for t in (linked, fifo):
            self.mark(t, 'repaid', self.ali)
        self.ok('POST', f'/transactions/{linked}/link', {'to_txn_id': small, 'kind': 'repayment'})
        self.mark(gift, 'spend', self.ali, category='Gifts')  # a gift: spending, never owed
        self.mark(self.txn(250_00, 'credit', 'Omar', '2026-10-20'), 'borrow', self.omar)
        [ali] = self.ok('GET', f'/people/contact/{self.ali}/lending')['items']
        self.assertEqual(ali['open'], M(400_00))
        self.assertEqual([(l['txn_id'], l['returned'], l['open']) for l in ali['lent']],
                         [(big, M(800_00), M(200_00)), (small, M(300_00), M(200_00))])  # the linked 300 went to the small one
        self.assertEqual([r['txn_id'] for r in ali['lent'][1]['repayments']], [linked])
        self.assertNotIn(gift, [l['txn_id'] for l in ali['lent']])
        [omar] = self.ok('GET', f'/people/contact/{self.omar}/lending')['items']
        self.assertEqual((omar['open'], omar['borrowed'][0]['open']), (M(-250_00), M(250_00)))  # I owe Omar

        before = self.ok('GET', '/insights/lookahead', query='months=3')
        nxt = engine.add_months(self.today[:7], 1)
        self.assertEqual(self.ok('PUT', f'/people/contact/{self.ali}/remind', {'currency': 'SAR', 'on': nxt + '-10'})['items'][0]['remind_on'], nxt + '-10')
        la = self.ok('GET', '/insights/lookahead', query='months=3')
        self.assertEqual(la['months'][1]['people'], M(400_00))
        self.assertEqual(la['months'][1]['free']['minor'], before['months'][1]['free']['minor'] + 400_00)
        self.assertEqual(la['months'][0]['free'], before['months'][0]['free'])
        self.assertEqual(sorted((p['person']['name'], p['open']['minor'], p['remind_on']) for p in la['people_open']),
                         [('Ali', 400_00, nxt + '-10'), ('Omar', -250_00, None)])  # Omar: no date, listed only
        self.ok('PUT', f'/people/contact/{self.ali}/remind', {'currency': 'SAR', 'on': None})
        self.assertEqual(self.ok('GET', '/insights/lookahead', query='months=3')['months'][1]['free'], before['months'][1]['free'])
        self.assertEqual(self.call('PUT', f'/api/people/contact/{self.ali}/remind', {'currency': 'SAR', 'on': 'soon'})[0], 400)
        self.assertEqual(self.call('GET', '/api/people/robot/x/lending')[0], 400)

        self.ok('POST', '/settle', {'person': {'kind': 'contact', 'id': self.ali}, 'currency': 'SAR'})
        self.assertEqual(self.ok('GET', f'/people/contact/{self.ali}/lending')['items'], [])  # settled up: starts again


for _name in [k for k in vars(test_v3_plan.PlanTest) if k.startswith('test_')]:  # the harness only: PlanTest's own tests run in their module
    setattr(LendingTest, _name, None)

if __name__ == '__main__':
    unittest.main()
