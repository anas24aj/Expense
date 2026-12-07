"""Home's "how this month is going": spent so far against last month and the usual by the same day (api.insights.pace)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # tests live next to app/*.py
from api.insights import pace  # noqa: E402


def t(day, minor, purpose='spend', direction='debit'):
    return {'day': day, 'amount_minor': minor, 'purpose': purpose, 'direction': direction, 'category': 'Food'}


class PaceTest(unittest.TestCase):
    def test_same_day_compare(self):
        txns = [t('2026-12-03', 100_00), t('2026-12-09', 999_00),  # after today: not yet
                t('2026-11-05', 300_00), t('2026-11-20', 500_00),  # last month: only up to day 7 counts
                t('2026-10-01', 600_00), t('2026-09-07', 0), t('2026-11-02', 50_00, direction='credit'),  # a refund lowers spending
                t('2026-10-02', 400_00, purpose='transfer')]  # not spending
        p = pace(txns, '2026-12', '2026-12-07', 'SAR')
        self.assertEqual(p['day'], 7)
        self.assertEqual(p['spent']['minor'], 100_00)  # the 9th is after today's day
        self.assertEqual(p['last_month']['minor'], 250_00)
        self.assertEqual(p['usual']['minor'], round((250_00 + 600_00 + 0) / 3))  # Nov, Oct, Sep all have rows

    def test_no_history_and_past_month(self):
        self.assertIsNone(pace([t('2026-12-01', 10_00)], '2026-12', '2026-12-07', 'SAR')['usual'])
        self.assertEqual(pace([t('2026-10-30', 10_00)], '2026-10', '2026-12-07', 'SAR')['spent']['minor'], 10_00)  # whole month


if __name__ == '__main__':
    unittest.main()
