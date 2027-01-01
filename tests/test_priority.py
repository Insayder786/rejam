import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ai
import priority
from bot import Bot
from storage import Store
from test_routine import FakeAPI
import test_web


class GuessTests(unittest.TestCase):
    def test_keywords(self):
        self.assertEqual(priority.guess('Shifokorga borish'), 1)
        self.assertEqual(priority.guess('Kommunal to‘lovni qilish'), 1)
        self.assertEqual(priority.guess('Mijozga hisobot topshirish'), 1)
        self.assertEqual(priority.guess('Film ko‘rish'), 3)
        self.assertEqual(priority.guess('Ingliz tili'), 2)
        # «-tish» qo'shimchasi yoki so'z ichidagi bo'lak hisoblanmaydi.
        self.assertEqual(priority.guess('Uyga qaytish'), 2)
        self.assertEqual(priority.guess('Taxminiy reja'), 2)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / 'db.sqlite3')
        self.store.set('owner', 1)

    def tearDown(self):
        self.store.db.close()
        self.dir.cleanup()

    def test_rule_then_ai_then_user(self):
        s = self.store
        tid = s.add(1, 'personal', 'Dorini ichish', '2026-12-18', None, 'a')
        self.assertEqual((s.task(1, tid)['priority'], s.task(1, tid)['prio_by']), (1, 'rule'))
        with mock.patch('ai.rate_priorities', return_value={tid: 2}):
            self.assertEqual(priority.rate_pending(s, ai), 1)
        self.assertEqual((s.task(1, tid)['priority'], s.task(1, tid)['prio_by']), (2, 'ai'))
        self.assertEqual(s.unrated(), [])
        s.set_priority(1, tid, 3, 'user')
        # Nom o'zgarsa ham foydalanuvchi tanlovi saqlanadi.
        s.edit(1, tid, 'personal', 'Shifokorga borish', '2026-12-18', None)
        self.assertEqual((s.task(1, tid)['priority'], s.task(1, tid)['prio_by']), (3, 'user'))

    def test_ai_failure_keeps_rule(self):
        tid = self.store.add(1, 'work', 'Hisobot', None, None, 'a')
        with mock.patch('ai.rate_priorities', return_value=None):
            self.assertIsNone(priority.rate_pending(self.store, ai))
        self.assertEqual(self.store.task(1, tid)['prio_by'], 'rule')

    def test_user_choice_not_overwritten_by_late_ai(self):
        tid = self.store.add(1, 'work', 'Hisobot', None, None, 'a')
        rows = self.store.unrated()
        self.store.set_priority(1, tid, 1, 'user')
        with mock.patch.object(self.store, 'unrated', return_value=rows), \
                mock.patch('ai.rate_priorities', return_value={tid: 3}):
            priority.rate_pending(self.store, ai)
        self.assertEqual((self.store.task(1, tid)['priority'], self.store.task(1, tid)['prio_by']), (1, 'user'))

    def test_today_list_sorted_by_priority(self):
        s = self.store
        low = s.add(1, 'personal', 'Film ko‘rish', '2026-12-18', None, 'a')
        high = s.add(1, 'work', 'Soliq to‘lovi', '2026-12-18', None, 'b')
        mid = s.add(1, 'work', 'Xat yozish', '2026-12-18', None, 'c')
        self.assertEqual([r['id'] for r in s.listing(1, 'today', '2026-12-18')], [high, mid, low])


class AppTests(unittest.TestCase):
    setUp, tearDown, call = test_web.WebTests.setUp, test_web.WebTests.tearDown, test_web.WebTests.call

    def test_app_sets_and_resets_priority(self):
        self.call('/api/tasks', {'title': 'Xat yozish', 'category': 'work', 'priority': 1})
        self.call('/api/tasks', {'title': 'Kitob', 'category': 'personal'})
        status, data = self.call('/api/tasks')
        by_title = {t['title']: t for t in data['tasks']}
        self.assertEqual((by_title['Xat yozish']['priority'], by_title['Xat yozish']['prio_by']), (1, 'user'))
        self.assertEqual(by_title['Kitob']['prio_by'], 'rule')
        tid = by_title['Xat yozish']['id']
        self.assertEqual(self.call('/api/tasks/%d' % tid, {'action': 'priority', 'priority': 'auto'})[0], 200)
        self.assertEqual(self.store.task(123, tid)['prio_by'], 'rule')
        self.assertEqual(self.call('/api/tasks/%d' % tid, {'action': 'priority', 'priority': 7})[0], 400)


class BotTests(unittest.TestCase):
    def test_detail_buttons_change_priority(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'db.sqlite3')
            store.set('owner', 7)
            api = FakeAPI()
            bot = Bot(api, store)
            tid = store.add(7, 'work', 'Xat yozish', None, None, 'a')
            bot.detail(7, tid)
            self.assertIn('Muhimlik: 🟠 O‘rta', api.sent()[-1]['text'])
            bot.callback(7, 'prio:%d:1' % tid)
            self.assertEqual((store.task(7, tid)['priority'], store.task(7, tid)['prio_by']), (1, 'user'))
            self.assertIn('🔴 Yuqori · o‘zingiz', api.sent()[-1]['text'])
            store.db.close()


if __name__ == '__main__':
    unittest.main()
