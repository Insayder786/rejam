import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import insights
from bot import CATEGORIES, Bot
from storage import Store
from test_routine import Clock, FakeAPI, at


class InsightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 't.sqlite3')
        self.store.set('owner', 1)
        self.n = 0

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def done(self, day, count=1, category='work'):
        for _ in range(count):
            self.n += 1
            tid = self.store.add(1, category, 'ish %d' % self.n, day, None, 's%d' % self.n)
            with self.store.db:
                self.store.db.execute('UPDATE tasks SET done=1, done_at=? WHERE id=?', (day + 'T10:00:00+05:00', tid))

    def test_empty_store_has_no_score(self):
        r = insights.report(self.store, 1, CATEGORIES, date(2026, 12, 9))
        self.assertIsNone(r['score'])
        self.assertEqual((r['streak'], r['done7'], len(r['days'])), (0, 0, 14))
        self.assertIn('Ertangi kun uchun', r['tips'][-1])

    def test_score_streak_and_upward_trend(self):
        today = date(2026, 12, 9)
        for back in range(7):  # bu hafta har kuni 2 ta
            self.done((today - timedelta(days=back)).isoformat(), 2)
        self.done((today - timedelta(days=10)).isoformat(), 3)  # o'tgan hafta jami 3 ta
        self.store.save_day(1, (today - timedelta(days=1)).isoformat(), 2, 2)
        r = insights.report(self.store, 1, CATEGORIES, today)
        self.assertEqual((r['done7'], r['prev7'], r['missed7'], r['active']), (14, 3, 2, 7))
        self.assertEqual(r['score'], round(100 * (0.7 * 14 / 16 + 0.3)))
        self.assertEqual((r['streak'], r['trend'], r['stars']), (7, 'up', 5))
        self.assertTrue(any('ketma-ket' in t for t in r['tips']))

    def test_streak_survives_until_today_is_over(self):
        today = date(2026, 12, 9)
        self.done('2026-12-08')
        self.done('2026-12-07')
        self.assertEqual(insights.report(self.store, 1, CATEGORIES, today)['streak'], 2)

    def test_overdue_and_heavy_tomorrow_tips(self):
        today = date(2026, 12, 9)
        self.store.add(1, 'family', 'Onamga qo‘ng‘iroq', '2026-12-04', None, 'old')
        for i in range(4):
            self.store.add(1, 'work', 'ertaga %d' % i, '2026-12-10', None, 'tm%d' % i)
        r = insights.report(self.store, 1, CATEGORIES, today)
        self.assertIn('«Onamga qo‘ng‘iroq» 5 kundan beri', r['tips'][0])
        self.assertIn('jami 5 ta', r['tips'][1])
        self.assertTrue(any('Ish bo‘limiga' in t for t in r['tips']))
        self.assertEqual(r['missed7'], 1)  # kun yakunlari yo'q: hozirgi kechikkanlar sanaladi

    def test_bot_closes_yesterday_once_and_shows_results(self):
        api = FakeAPI()
        bot = Bot(api, self.store)
        self.done('2026-12-08', 2)
        self.store.add(1, 'work', 'qolgan', '2026-12-08', None, 'left')
        self.store.set('morning_day', '2026-12-09')
        with Clock(at('2026-12-09T00:01')):
            bot.remind()
            bot.remind()
            self.assertEqual(self.store.missed_by_day(1, '2026-12-01'), {'2026-12-08': 1})
            bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'}, 'text': '📈 Natijalar'}})
        text = api.sent()[-1]['text']
        self.assertIn('📈 Natijalar', text)
        self.assertIn('Ball:', text)

    def test_evening_report_contains_score_and_advice(self):
        api = FakeAPI()
        bot = Bot(api, self.store)
        self.done('2026-12-09')
        self.store.add(1, 'work', 'qolgan ish', '2026-12-09', None, 'l1')
        self.store.set('morning_day', '2026-12-09')
        self.store.set('closed_day', '2026-12-08')
        with Clock(at('2026-12-09T21:00')):
            bot.remind()
        text = api.sent()[-1]['text']
        self.assertIn('🌙 Kun yakuni', text)
        self.assertIn('📊 Haftalik ball', text)
        self.assertIn('🧠 Maslahat', text)


if __name__ == '__main__':
    unittest.main()
