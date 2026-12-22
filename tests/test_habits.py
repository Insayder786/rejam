import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import habits
from storage import TZ, Store, next_occurrence, repeat_label, valid_repeat


class RepeatTests(unittest.TestCase):
    def test_kinds(self):
        wed = date(2026, 12, 9)  # chorshanba
        self.assertEqual(next_occurrence('alt', wed, wed + timedelta(days=1)), wed + timedelta(days=2))
        self.assertEqual(next_occurrence('w:04', wed, wed), date(2026, 12, 11))  # juma
        self.assertEqual(next_occurrence('w:04', wed, date(2026, 12, 12)), date(2026, 12, 14))  # dushanba
        self.assertTrue(valid_repeat('w:024') and valid_repeat('alt'))
        for bad in ('w:', 'w:42', 'w:007', 'w:7', 'monthly', None):
            self.assertFalse(valid_repeat(bad), bad)
        self.assertEqual(repeat_label('w:024'), 'Du, Ch, Ju')
        self.assertEqual(repeat_label('alt'), 'Kun ora')


class HabitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'h.sqlite3')

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def at(self, day):
        return mock.patch('storage.now', return_value=datetime.fromisoformat(day + 'T09:00').replace(tzinfo=TZ))

    def test_streak_rate_and_weeks(self):
        with self.at('2026-12-01'):
            hid = self.store.add(1, 'personal', 'Sport', '2026-12-01', None, 's1', 'daily')
        # 1–4 dekabr bajarildi, 5-dekabr o'tkazib yuborildi, 6–9 bajarildi, 10-dekabr — bugun, hali navbatda.
        for n in range(1, 10):
            day = '2026-12-%02d' % n
            with self.at(day):
                self.store.roll_repeating(date.fromisoformat(day))
                if n != 5:
                    self.store.complete(1, hid, True)
        with self.at('2026-12-10'):
            self.store.roll_repeating(date(2026, 12, 10))
            data = habits.report(self.store, 1, date(2026, 12, 10))
        h = data['items'][0]
        self.assertEqual((h['streak'], h['best'], h['total']), (4, 4, 8))
        self.assertEqual(h['rate30'], round(100 * 8 / 9))
        self.assertTrue(h['due'])
        self.assertIsNone(h['done_today'])
        self.assertEqual(h['last14'][-1], 'today')
        self.assertEqual(h['last14'][-6], 'miss')
        self.assertEqual(h['last14'][0], 'off')  # boshlanishidan oldingi kun
        self.assertEqual(data['weeks'][-1]['planned'], 3)  # 7–9-dekabr (dushanbadan beri)
        self.assertEqual((data['weeks'][-2]['done'], data['weeks'][-2]['planned']), (5, 6))
        self.assertEqual((data['today_done'], data['today_planned']), (0, 1))
        self.assertIn('🔥 4', habits.text(data))

        with self.at('2026-12-10'):
            self.store.complete(1, hid, True)
            h = habits.report(self.store, 1, date(2026, 12, 10))['items'][0]
        self.assertEqual(h['streak'], 5)
        self.assertFalse(h['due'])
        self.assertTrue(h['done_today'])
        # Bugungi belgini qaytarish: ish yana bugunga qaytadi.
        with self.at('2026-12-10'):
            self.store.complete(1, h['done_today'], False)
            h = habits.report(self.store, 1, date(2026, 12, 10))['items'][0]
        self.assertEqual((h['streak'], h['due']), (4, True))

    def test_every_other_day_skips_rest_days(self):
        with self.at('2026-12-01'):
            hid = self.store.add(1, 'personal', 'Yugurish', '2026-12-01', None, 's2', 'alt')
        for day in ('2026-12-01', '2026-12-03', '2026-12-05'):
            with self.at(day):
                self.store.roll_repeating(date.fromisoformat(day))
                self.store.complete(1, hid, True)
        h = habits.report(self.store, 1, date(2026, 12, 6))['items'][0]
        self.assertEqual(h['next'], '2026-12-07')
        self.assertEqual((h['streak'], h['rate30']), (3, 100))
        self.assertEqual(h['last14'][-1], 'off')

    def test_empty(self):
        data = habits.report(self.store, 1, date(2026, 12, 10))
        self.assertEqual(data['items'], [])
        self.assertIn('Hali doimiy ish yo‘q', habits.text(data))


if __name__ == '__main__':
    unittest.main()


class BotHabitTests(unittest.TestCase):
    def setUp(self):
        from test_bot import FakeAPI
        from bot import Bot
        from storage import now
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'b.sqlite3')
        self.store.set('owner', 123)
        self.store.set('morning_day', now().date().isoformat())
        self.api = FakeAPI()
        self.bot = Bot(self.api, self.store, 'https://rejam.example')
        self.today = now().date().isoformat()

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_button_lists_habits_and_marks_done(self):
        hid = self.store.add(123, 'personal', 'Sport', self.today, None, 'h1', 'daily')
        self.bot.handle({'message': {'from': {'id': 123}, 'chat': {'id': 123, 'type': 'private'}, 'text': '🔁 Doimiy ishlar'}})
        sent = [k for m, k in self.api.calls if m == 'sendMessage'][-1]
        self.assertIn('Sport', sent['text'])
        rows = sent['reply_markup']['inline_keyboard']
        self.assertEqual(rows[0][0]['callback_data'], 'hdone:%d' % hid)
        self.assertEqual(rows[-1][0]['web_app']['url'], 'https://rejam.example#habits')
        self.bot.handle({'callback_query': {'id': 'cb', 'from': {'id': 123}, 'data': 'hdone:%d' % hid,
                                            'message': {'chat': {'id': 123, 'type': 'private'}}}})
        self.assertGreater(self.store.task(123, hid)['day'], self.today)
        self.assertIn(self.today, self.store.habit_log(123, hid))
        sent = [k for m, k in self.api.calls if m == 'sendMessage'][-1]
        self.assertIn('✅ Sport', sent['text'])
        # Ikkinchi bosish ikki marta sanamaydi.
        self.bot.handle({'callback_query': {'id': 'cb2', 'from': {'id': 123}, 'data': 'hdone:%d' % hid,
                                            'message': {'chat': {'id': 123, 'type': 'private'}}}})
        self.assertEqual(len(self.store.habit_log(123, hid)), 1)

    def test_every_other_day_in_bot_flow(self):
        self.bot.handle({'message': {'from': {'id': 123}, 'chat': {'id': 123, 'type': 'private'}, 'text': '/odat'}})
        sent = [k for m, k in self.api.calls if m == 'sendMessage'][-1]
        self.assertIn('Hali doimiy ish yo‘q', sent['text'])


class WebRepeatTests(unittest.TestCase):
    def test_parse_accepts_new_kinds(self):
        import web
        for repeat in ('alt', 'w:135'):
            category, title, day, reminder, got = web.parse_task({'title': 'Til', 'category': 'career', 'day': None, 'repeat': repeat})
            self.assertEqual(got, repeat)
            self.assertIsNotNone(day)
        with self.assertRaises(web.BadRequest):
            web.parse_task({'title': 'Til', 'category': 'career', 'repeat': 'w:9'})
