import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import habits
import steps
from storage import Store, now


class StepsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 's.sqlite3')
        self.store.set('owner', 123)
        self.today = now().date()

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_parse_count(self):
        for raw, want in ((12345, 12345), ('12 345', 12345), ('12,345', 12345), ('12345.6', 12345),
                          ('9 430 шагов', 9430), (12345.9, 12345), ('', 0), ('  ', 0), ('12345.6 count', 12345),
                          ('0\n8 120', 8120), (['3 000', 4000], 4000), ([], 0), (None, None), ('abc', None), (True, None), ('99999999', None)):
            self.assertEqual(steps.parse_count(raw), want, raw)

    def test_parse_amount(self):
        for raw, kind, want in (('423,5 kcal', 'kcal', 423.5), ('8.31 km', 'km', 8.31), ('1 234,5', 'kcal', 1234.5),
                                ('1,234 kcal', 'kcal', 1234.0), ('850 m', 'km', 0.85), ('5 mi', 'km', 8.05),
                                ('1800 kJ', 'kcal', 430.2), (['312.7 kcal'], 'kcal', 312.7), (512, 'kcal', 512.0),
                                ('', 'km', 0.0), (None, 'kcal', None), ('abc', 'km', None), ('999 km', 'km', None)):
            self.assertEqual(steps.parse_amount(raw, kind), want, raw)

    def test_calories_distance_saved_or_estimated(self):
        steps.enable(self.store, 123)
        steps.record(self.store, 123, 8000)
        data = steps.report(self.store, 123)
        self.assertEqual((data['kcal'], data['km'], data['kcal_est'], data['km_est']), (320, 6.0, True, True))
        steps.record(self.store, 123, 9000, kcal=410.4, km=6.73)
        steps.record(self.store, 123, 9000, kcal=300.0)  # kechikkan kichik qiymat kamaytirmaydi, km saqlanadi
        data = steps.report(self.store, 123)
        self.assertEqual((data['kcal'], data['km'], data['kcal_est'], data['km_est']), (410, 6.7, False, False))
        self.assertEqual((data['kcal_goal'], data['km_goal']), (600, 11.2))
        self.assertEqual(data['days'][-1]['kcal'], 410)
        self.assertIsNone(data['days'][0]['kcal'])

    def test_goal_completes_habit_once_and_never_decreases(self):
        hid = steps.enable(self.store, 123)
        self.assertEqual(self.store.task(123, hid)['title'], '👟 15 000 qadam')
        self.assertEqual(steps.record(self.store, 123, 8000), (8000, False))
        self.assertEqual(steps.record(self.store, 123, 5000), (8000, False))  # kechikkan eski qiymat
        self.assertEqual(steps.record(self.store, 123, 15200), (15200, True))
        self.assertEqual(steps.record(self.store, 123, 16000), (16000, False))  # ikkinchi marta sanalmaydi
        log = self.store.habit_log(123, hid)
        self.assertEqual(list(log), [self.today.isoformat()])
        h = habits.report(self.store, 123)['items'][0]
        self.assertEqual((h['streak'], h['done_today'] is not None), (1, True))
        data = steps.report(self.store, 123)
        self.assertEqual((data['today'], data['goal'], data['habit']), (16000, 15000, hid))

    def test_yesterday_after_midnight_and_goal_change(self):
        hid = steps.enable(self.store, 123)
        yesterday = self.today - timedelta(days=1)
        total, reached = steps.record(self.store, 123, 15500, yesterday)
        self.assertTrue(reached)
        self.assertIn(yesterday.isoformat(), self.store.habit_log(123, hid))
        self.assertEqual(self.store.task(123, hid)['day'], self.today.isoformat())  # bugungisi hali ochiq
        with self.assertRaises(ValueError):
            steps.record(self.store, 123, 100, self.today + timedelta(days=1))
        steps.enable(self.store, 123, 12000)
        self.assertEqual(self.store.task(123, hid)['title'], '👟 12 000 qadam')
        self.assertEqual(steps.record(self.store, 123, 12000), (12000, True))

    def test_deleted_habit_is_recreated(self):
        hid = steps.enable(self.store, 123)
        self.store.delete(123, hid)
        self.assertIsNone(steps.habit_id(self.store, 123))
        self.assertIsNotNone(self.store.task(123, steps.enable(self.store, 123)))
        self.assertTrue(steps.habit_id(self.store, 123))

    def test_goal_without_habit_adds_done_task_once(self):
        hid = steps.enable(self.store, 123)
        self.store.delete(123, hid)
        self.assertEqual(steps.record(self.store, 123, 14000), (14000, False))
        self.assertEqual(steps.record(self.store, 123, 15100), (15100, True))
        self.assertEqual(steps.record(self.store, 123, 17000), (17000, False))
        yesterday = self.today - timedelta(days=1)
        self.assertEqual(steps.record(self.store, 123, 15500, yesterday), (15500, True))
        rows = self.store.db.execute("SELECT title, day, done, done_at FROM tasks WHERE source LIKE 'steps-done:%' ORDER BY day").fetchall()
        self.assertEqual([(r[0], r[1], r[2]) for r in rows],
                         [('👟 15 000 qadam', yesterday.isoformat(), 1), ('👟 15 000 qadam', self.today.isoformat(), 1)])
        self.assertTrue(rows[0][3].startswith(yesterday.isoformat()))


class StepsEndpointTests(unittest.TestCase):
    def setUp(self):
        import web
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'w.sqlite3'
        store = Store(self.path)
        store.set('owner', 123)
        steps.enable(store, 123)
        self.key = steps.token(store)
        store.db.close()
        self.sent = []
        self.server = web.serve(self.path, lambda x: None, '127.0.0.1', 0,
                                notify=lambda owner, text: self.sent.append((owner, text)))
        self.url = 'http://127.0.0.1:%d/api/steps' % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def post(self, body, key=None):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method='POST',
                                     headers={'Content-Type': 'application/json', 'X-Rejam-Key': key or ''})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_key_required_and_goal_message(self):
        self.assertEqual(self.post({'steps': 100}, 'wrong')[0], 403)
        self.assertEqual(self.post({'steps': 100})[0], 403)
        self.assertEqual(self.post({'steps': 'abc'}, self.key)[0], 400)
        status, data = self.post({'steps': '9 430'}, self.key)
        self.assertEqual((status, data['steps'], data['reached']), (200, 9430, False))
        self.assertIn('Apple Health ulandi', self.sent[-1][1])
        status, data = self.post({'steps': 15001}, self.key)
        self.assertTrue(data['reached'])
        self.assertIn('Bugungi maqsad bajarildi', self.sent[-1][1])
        self.assertEqual(len(self.sent), 2)
        self.post({'steps': 16000}, self.key)
        self.assertEqual(len(self.sent), 2)
        status, data = self.post({'steps': '16 100', 'calories': '612,3 kcal', 'distance': '12.04 km'}, self.key)
        self.assertEqual((status, data['calories'], data['distance']), (200, 612.3, 12.04))


class StepsDisabledTests(unittest.TestCase):
    def test_partner_copy_hides_steps(self):
        import web
        with mock.patch.dict('os.environ', {'REJAM_STEPS': '0'}):
            self.assertFalse(steps.enabled())
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'p.sqlite3'
                store = Store(path)
                store.set('owner', 123)
                steps.enable(store, 123)
                key = steps.token(store)
                store.db.close()
                server = web.serve(path, lambda x: None, '127.0.0.1', 0)
                try:
                    import urllib.error
                    import urllib.request
                    req = urllib.request.Request('http://127.0.0.1:%d/api/steps' % server.server_address[1],
                                                 data=b'{"steps": 100}', method='POST',
                                                 headers={'Content-Type': 'application/json', 'X-Rejam-Key': key})
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        urllib.request.urlopen(req)
                    self.assertEqual(err.exception.code, 404)
                finally:
                    server.shutdown()
                    server.server_close()
        self.assertTrue(steps.enabled())


class BotStepsTests(unittest.TestCase):
    def setUp(self):
        from test_bot import FakeAPI
        from bot import Bot
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'b.sqlite3')
        self.store.set('owner', 123)
        self.store.set('morning_day', now().date().isoformat())
        self.api = FakeAPI()
        self.bot = Bot(self.api, self.store, 'https://rejam.example')

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def say(self, text):
        self.bot.handle({'message': {'from': {'id': 123}, 'chat': {'id': 123, 'type': 'private'}, 'text': text}})
        return [k for m, k in self.api.calls if m == 'sendMessage']

    def test_partner_copy_has_no_qadam(self):
        with mock.patch.dict('os.environ', {'REJAM_STEPS': '0'}):
            sent = self.say('/qadam')
            self.assertIn('Tugmalardan foydalaning', sent[-1]['text'])
            self.assertIsNone(self.store.get('steps_token'))
            help_text = self.say('/help')[-1]['text']
            self.assertNotIn('Qadamlar', help_text)
            self.assertIn('Natijalar', help_text)

    def test_qadam_sets_up_and_sends_key(self):
        sent = self.say('/qadam')
        self.assertIn('https://rejam.example/api/steps', sent[-2]['text'])
        self.assertEqual(sent[-1]['text'], self.store.get('steps_token'))
        self.assertTrue(steps.habit_id(self.store, 123))
        sent = self.say('/qadam 12 000')
        self.assertIn('12 000', sent[-2]['text'] + sent[-3]['text'])
        self.assertEqual(steps.goal(self.store), 12000)
        self.assertIn('son bilan', self.say('/qadam 50')[-1]['text'])


if __name__ == '__main__':
    unittest.main()
