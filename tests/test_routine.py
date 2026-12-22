import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from bot import Bot
from storage import TZ, Store, next_occurrence


class FakeAPI:
    def __init__(self):
        self.calls = []

    def call(self, method, **kwargs):
        self.calls.append((method, kwargs))
        return True

    def sent(self):
        return [kw for method, kw in self.calls if method == 'sendMessage']


class Clock:
    """Vaqtni qotirib qo'yadi: storage va bot bir xil «hozir»ni ko'radi."""

    def __init__(self, value):
        self.value = value
        self.patches = [mock.patch('storage.now', self), mock.patch('bot.now', self), mock.patch('insights.now', self)]

    def __call__(self):
        return self.value

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=TZ)


class RoutineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 't.sqlite3')
        self.store.set('owner', 1)
        self.api = FakeAPI()
        self.bot = Bot(self.api, self.store)

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def press(self, data):
        self.bot.handle({'callback_query': {'id': 'cb', 'from': {'id': 1}, 'data': data,
                                            'message': {'chat': {'id': 1, 'type': 'private'}}}})
        return [kw.get('text') for m, kw in self.api.calls if m == 'answerCallbackQuery'][-1]

    def say(self, text):
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'}, 'text': text}})

    def test_next_occurrence(self):
        wed = date(2026, 12, 9)
        self.assertEqual(next_occurrence('daily', wed, wed), wed)
        self.assertEqual(next_occurrence('weekdays', wed, date(2026, 12, 12)), date(2026, 12, 14))  # shanba → dushanba
        self.assertEqual(next_occurrence('weekly', wed, date(2026, 12, 10)), date(2026, 12, 16))

    def test_daily_done_goes_to_archive_and_moves_on(self):
        with Clock(at('2026-12-09T21:00')):
            task = self.store.add(1, 'personal', 'Kitob o‘qish', '2026-12-09', at('2026-12-09T20:00').isoformat(), 'k', 'daily')
            self.store.mark_reminded(task, 1)
            self.assertIn('Keyingi safar: 2026-12-10', self.press('qdone:%s' % task))
            row = self.store.task(1, task)
            self.assertEqual((row['day'], row['reminder'][11:16], row['reminded'], row['done']), ('2026-12-10', '20:00', 0, 0))
            done = self.store.db.execute('SELECT * FROM tasks WHERE done=1').fetchall()
            self.assertEqual([(d['title'], d['day']) for d in done], [('Kitob o‘qish', '2026-12-09')])
            # Eskirgan tugma qayta bosilsa, ertangi kun oldindan bajarilib ketmaydi.
            self.press('qdone:%s' % task)
            self.assertEqual(self.store.task(1, task)['day'], '2026-12-10')
            self.assertEqual(len(self.store.db.execute('SELECT * FROM tasks WHERE done=1').fetchall()), 1)

    def test_reopening_archived_copy_restores_task(self):
        with Clock(at('2026-12-09T21:00')):
            task = self.store.add(1, 'personal', 'Sport', '2026-12-09', None, 's', 'daily')
            self.store.complete(1, task, True)
            copy = self.store.db.execute('SELECT id FROM tasks WHERE done=1').fetchone()[0]
            self.store.complete(1, copy, False)
            self.assertIsNone(self.store.task(1, copy))
            self.assertEqual(self.store.task(1, task)['day'], '2026-12-09')

    def test_missed_repeating_rolls_to_today(self):
        task = self.store.add(1, 'personal', 'Kitob', '2026-12-07', at('2026-12-07T20:00').isoformat(), 'k', 'weekdays')
        self.store.mark_reminded(task, 3)
        self.store.roll_repeating(date(2026, 12, 12))  # shanba
        row = self.store.task(1, task)
        self.assertEqual((row['day'], row['reminder'][11:16], row['reminded']), ('2026-12-14', '20:00', 0))

    def test_reminder_stages_now_plus2_plus4(self):
        self.store.set('morning_day', '2026-12-09')
        self.store.set('evening_day', '2026-12-09')
        task = self.store.add(1, 'work', 'Hisobot', '2026-12-09', at('2026-12-09T10:00').isoformat(), 'h')
        for hour, expected in (('09:59', 0), ('10:00', 1), ('11:00', 1), ('12:00', 2), ('15:59', 2), ('16:00', 3), ('23:00', 3)):
            with Clock(at('2026-12-09T' + hour)):
                self.bot.remind()
            self.assertEqual(len(self.api.sent()), expected, hour)
        texts = [kw['text'] for kw in self.api.sent()]
        self.assertTrue(texts[1].startswith('⏰ 2 soat'))
        self.assertIn('8:00', texts[2])
        buttons = self.api.sent()[0]['reply_markup']['inline_keyboard'][0]
        self.assertEqual(buttons[0]['callback_data'], 'qdone:%s' % task)

    def test_bot_down_long_sends_one_message_not_three(self):
        self.store.set('morning_day', '2026-12-09')
        self.store.add(1, 'work', 'Hisobot', '2026-12-09', at('2026-12-09T08:00').isoformat(), 'h')
        with Clock(at('2026-12-09T20:00')):
            self.bot.remind()
            self.bot.remind()
        self.assertEqual(len(self.api.sent()), 1)
        self.assertTrue(self.api.sent()[0]['text'].startswith('⚠️'))

    def test_done_task_is_not_reminded(self):
        self.store.set('morning_day', '2026-12-09')
        task = self.store.add(1, 'work', 'Hisobot', '2026-12-09', at('2026-12-09T10:00').isoformat(), 'h')
        with Clock(at('2026-12-09T10:00')):
            self.bot.remind()
            self.press('qdone:%s' % task)
        with Clock(at('2026-12-09T13:00')):
            self.bot.remind()
        self.assertEqual(len(self.api.sent()), 1)

    def test_morning_list_once_at_8_with_overdue_and_untimed(self):
        self.store.add(1, 'family', 'Bozorlik', '2026-12-07', None, 'a')        # vaqtsiz, muddati o'tgan
        self.store.add(1, 'work', 'Hisobot', '2026-12-09', None, 'b')           # bugungi, vaqtsiz
        self.store.add(1, 'career', 'Kurs', '2026-12-10', None, 'c')            # ertangi — ro'yxatga kirmaydi
        self.store.add(1, 'personal', 'G‘oyalar', None, None, 'd')              # sanasiz — kirmaydi
        with Clock(at('2026-12-09T07:59')):
            self.bot.remind()
        self.assertEqual(self.api.sent(), [])
        with Clock(at('2026-12-09T08:00')):
            self.bot.remind()
            self.bot.remind()
        sent = self.api.sent()
        self.assertEqual(len(sent), 1)
        self.assertIn('2 ta ish', sent[0]['text'])
        self.assertIn('⚠️ Bozorlik', sent[0]['text'])
        self.assertNotIn('Kurs', sent[0]['text'])
        self.assertEqual(len(sent[0]['reply_markup']['inline_keyboard']), 2)
        with Clock(at('2026-12-10T09:30')):  # Bajarilmaguncha ertasi kuni ham keladi.
            self.bot.remind()
        self.assertEqual(len(self.api.sent()), 2)

    def test_evening_report_once_at_21(self):
        self.store.set('morning_day', '2026-12-09')
        with Clock(at('2026-12-09T18:00')):
            done = self.store.add(1, 'work', 'Hisobot', '2026-12-09', None, 'a')
            self.store.complete(1, done, True)
            self.store.add(1, 'family', 'Bozorlik', '2026-12-08', None, 'b')
            self.store.add(1, 'career', 'Kurs', '2026-12-12', None, 'c')
        with Clock(at('2026-12-09T20:59')):
            self.bot.remind()
        self.assertEqual(self.api.sent(), [])
        with Clock(at('2026-12-09T21:00')):
            self.bot.remind()
            self.bot.remind()
        sent = self.api.sent()
        self.assertEqual(len(sent), 1)
        self.assertIn('1 ta bajarildi, 1 ta qoldi', sent[0]['text'])
        self.assertIn('• Hisobot', sent[0]['text'])
        self.assertNotIn('Kurs', sent[0]['text'])
        self.assertEqual(sent[0]['reply_markup']['inline_keyboard'][-1][0]['callback_data'], 'eve:2026-12-09')

    def test_postpone_rest_keeps_time_and_weekly_schedule(self):
        with Clock(at('2026-12-09T21:05')):  # chorshanba
            plain = self.store.add(1, 'work', 'Taklif', '2026-12-09', at('2026-12-09T15:00').isoformat(), 'a')
            weekly = self.store.add(1, 'family', 'Onaga qo‘ng‘iroq', '2026-12-09', None, 'b', 'weekly')
            self.store.mark_reminded(plain, 3)
            self.assertIn('2 ta ish ertaga', self.press('eve:2026-12-09'))
            row = self.store.task(1, plain)
            self.assertEqual((row['day'], row['reminder'][11:16], row['reminded']), ('2026-12-10', '15:00', 0))
            self.assertEqual(self.store.task(1, weekly)['day'], '2026-12-16')
        with Clock(at('2026-12-10T21:05')):  # Kechagi tugma bugungi ishlarni surmaydi.
            self.assertIn('eskirgan', self.press('eve:2026-12-09'))
            self.assertEqual(self.store.task(1, plain)['day'], '2026-12-10')

    def test_no_evening_message_on_empty_day(self):
        with Clock(at('2026-12-09T21:30')):
            self.bot.remind()
        self.assertEqual(self.api.sent(), [])

    def test_add_daily_task_in_bot(self):
        with Clock(at('2026-12-09T21:00')):
            self.say('Kitob o‘qish 30 daqiqa')
            key = self.bot.draft()['id']
            self.press('draft:%s:cat:personal' % key)
            self.press('draft:%s:day:repeat' % key)
            self.press('draft:%s:repeat:daily' % key)
            self.say('20:00')  # Bugungi 20:00 o'tib ketgan — ertadan boshlanadi.
            row = self.store.db.execute('SELECT * FROM tasks').fetchone()
        self.assertEqual((row['repeat'], row['day'], row['reminder'][11:16]), ('daily', '2026-12-10', '20:00'))


if __name__ == '__main__':
    unittest.main()
