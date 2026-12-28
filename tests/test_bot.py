import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from bot import Bot
from storage import Store, now


class FakeAPI:
    def __init__(self):
        self.calls = []

    def call(self, method, **kwargs):
        self.calls.append((method, kwargs))
        return True


class BotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'test.sqlite3'
        self.store = Store(self.path)
        self.store.set('owner', 123)
        # Ertalabki ro'yxat va kun yakuni alohida tekshiriladi: testlar soat nechada yurgizilishiga bog'liq emas.
        self.store.set('morning_day', now().date().isoformat())
        self.store.set('evening_day', now().date().isoformat())
        self.api = FakeAPI()
        self.bot = Bot(self.api, self.store)

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def message(self, text, owner=123, chat_type='private'):
        self.bot.handle({'message': {'from': {'id': owner}, 'chat': {'id': owner, 'type': chat_type}, 'text': text}})

    def callback(self, data, owner=123):
        self.bot.handle({'callback_query': {'id': 'cb', 'from': {'id': owner}, 'data': data,
            'message': {'chat': {'id': owner, 'type': 'private'}}}})

    def add(self, source='one', day=None, reminder=None, owner=123):
        return self.store.add(owner, 'work', 'Taklif tayyorlash', day, reminder, source)

    def test_full_flow_and_persistence(self):
        self.message('Ingliz tili o‘rganish')
        draft_id = self.bot.draft()['id']
        self.callback('draft:%s:cat:career' % draft_id)
        self.callback('draft:%s:day:none' % draft_id)
        self.assertIsNone(self.bot.draft())
        other = Store(self.path)
        rows = other.listing(123, 'career', now().date().isoformat())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['title'], 'Ingliz tili o‘rganish')
        other.db.close()
        self.callback('done:%s' % rows[0]['id'])
        self.callback('done:%s' % rows[0]['id'])
        self.assertEqual(self.store.task(123, rows[0]['id'])['done'], 1)
        self.callback('undo:%s' % rows[0]['id'])
        self.assertEqual(self.store.task(123, rows[0]['id'])['done'], 0)

    def test_unauthorized_and_group_cannot_modify(self):
        task_id = self.add()
        self.callback('done:%s' % task_id, owner=999)
        self.message('Guruhdagi maxfiy ish', chat_type='group')
        self.assertEqual(self.store.task(123, task_id)['done'], 0)
        self.assertIsNone(self.bot.draft())
        self.store.complete(999, task_id, True)
        self.assertEqual(self.store.task(123, task_id)['done'], 0)

    def test_private_pairing(self):
        self.store.set('owner', '')
        self.store.set('pair_code', 'a-secret-code')
        self.message('/start wrong', owner=999)
        self.assertFalse(self.store.get('owner'))
        self.message('/start a-secret-code')
        self.assertEqual(self.store.get('owner'), '123')
        self.assertFalse(self.store.get('pair_code'))

    def test_stale_buttons_do_not_change_new_draft(self):
        self.message('Birinchi')
        old = self.bot.draft()['id']
        self.message('/cancel')
        self.message('Ikkinchi')
        current = self.bot.draft()['id']
        self.callback('draft:%s:cat:family' % old)
        self.callback('cancel:' + old)
        self.assertEqual(self.bot.draft()['id'], current)
        self.assertIsNone(self.bot.draft()['category'])

    def test_date_and_reminder_validation(self):
        self.message('Kitob o‘qish')
        key = self.bot.draft()['id']
        self.callback('draft:%s:cat:personal' % key)
        self.message('2020-01-01')
        self.assertEqual(self.bot.draft()['stage'], 'day')
        self.callback('draft:%s:day:tomorrow' % key)
        self.message('25:99')
        self.assertEqual(self.bot.draft()['stage'], 'reminder')
        self.message('18:30')
        task = self.store.task(123, 1)
        self.assertTrue(task['reminder'].endswith('18:30:00+05:00'))

    def test_due_reminders_only_once_and_ignore_completed(self):
        past = (now() - timedelta(minutes=10)).isoformat()
        future = (now() + timedelta(days=1)).isoformat()
        a = self.add('a', reminder=past)
        b = self.add('b', reminder=past)
        self.add('c', reminder=future)
        self.store.complete(123, b, True)
        self.bot.remind()
        self.bot.remind()
        self.assertEqual(len(self.api.calls), 1)
        self.assertEqual(self.store.task(123, a)['reminded'], 1)

    def test_today_includes_overdue_but_not_undated_or_future(self):
        today = now().date()
        for i, day in enumerate((None, today, today - timedelta(days=1), today + timedelta(days=1))):
            self.add(str(i), day.isoformat() if day else None)
        rows = self.store.listing(123, 'today', today.isoformat())
        self.assertEqual(len(rows), 2)

    def test_paging_and_duplicate_save(self):
        for i in range(12):
            self.add(str(i))
        self.add('0')
        first = self.store.listing(123, 'all', now().date().isoformat())
        second = self.store.listing(123, 'all', now().date().isoformat(), 8)
        self.assertEqual(len(first), 9)
        self.assertEqual(len(second), 4)
        self.assertFalse(set(r['id'] for r in first[:8]) & set(r['id'] for r in second))

    def test_site_link_is_one_time_button(self):
        self.bot.webapp_url = 'https://rejam.example'
        self.message('/sayt')
        markup = self.api.calls[-1][1]['reply_markup']
        url = markup['inline_keyboard'][0][0]['url']
        self.assertTrue(url.startswith('https://rejam.example/login?code='))
        self.assertNotIn(url, self.api.calls[-1][1]['text'])
        code = url.split('code=')[1]
        self.assertTrue(self.store.use_login(code))
        self.assertIsNone(self.store.use_login(code))

    def test_move_tomorrow_keeps_reminder_time(self):
        reminder = (now() - timedelta(hours=1)).replace(second=0, microsecond=0)
        task_id = self.add(day=now().date().isoformat(), reminder=reminder.isoformat())
        self.store.mark_reminded(task_id, 2)
        self.callback('tomorrow:%s' % task_id)
        task = self.store.task(123, task_id)
        tomorrow = (now().date() + timedelta(days=1)).isoformat()
        self.assertEqual(task['day'], tomorrow)
        self.assertEqual(task['reminder'][:16], tomorrow + 'T' + reminder.strftime('%H:%M'))
        self.assertEqual(task['reminded'], 0)

if __name__ == '__main__':
    unittest.main()
