"""2026-12 tekshiruvida topilgan nuqsonlar qaytib kelmasligi uchun testlar."""
import gzip
import os
import socket
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from unittest import mock

import ai
import backup
import run
import test_web
import web
from bot import Bot, parse_clock, parse_day
from storage import Store, fits, next_occurrence, now, repeat_label, valid_repeat
from telegram_api import APIError
from test_routine import Clock, FakeAPI, at


class FlakyAPI(FakeAPI):
    """`fail` berilgan bo'lsa xabar yuborish shu xato bilan tugaydi."""
    fail = None

    def call(self, method, **kwargs):
        if method == 'sendMessage' and self.fail:
            raise APIError(self.fail)
        if method == 'sendMessage' and len(kwargs['text']) > 4096:
            raise APIError(400)
        return super().call(method, **kwargs)


class BotCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.store = Store(self.dir / 't.sqlite3')
        self.store.set('owner', 1)
        self.api = FlakyAPI()
        self.bot = Bot(self.api, self.store)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('GEMINI_API_KEY', None)

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def tick(self, text):
        before = len(self.api.sent())
        with Clock(at(text)):
            self.bot.remind()
        return [kw['text'].split('\n')[0] for kw in self.api.sent()[before:]]

    def press(self, data, message=None):
        self.bot.handle({'callback_query': {'id': 'cb', 'from': {'id': 1}, 'data': data,
                         'message': dict({'chat': {'id': 1, 'type': 'private'}}, **(message or {}))}})
        return [kw.get('text') for m, kw in self.api.calls if m == 'answerCallbackQuery'][-1]

    def say(self, **message):
        self.bot.handle({'message': dict({'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'}}, **message)})

    def quiet_digests(self, *days):
        self.store.set('morning_hour', 'off')
        self.store.set('evening_hour', 'off')


class ReminderTests(BotCase):
    def remind_at(self, time, day='2026-12-21'):
        return self.store.add(1, 'work', 'Dori', day, at(day + 'T' + time).isoformat(), 'r' + time)

    def test_reminder_survives_network_failure(self):
        self.quiet_digests()
        self.remind_at('10:00')
        self.api.fail = 'network'
        with self.assertRaises(APIError):
            self.tick('2026-12-21T10:00')
        self.api.fail = None
        self.assertEqual(self.tick('2026-12-21T10:01'), ['🔔 Vaqti bo‘ldi'])
        self.assertEqual(self.tick('2026-12-21T10:02'), [])

    def test_digests_survive_network_failure(self):
        self.store.add(1, 'work', 'Hisobot', '2026-12-21', None, 'a')
        for time in ('08:00', '21:00'):
            self.api.fail = 503
            with self.assertRaises(APIError):
                self.tick('2026-12-21T' + time)
            self.api.fail = None
            self.assertEqual(len(self.tick('2026-12-21T' + time)), 1, time)
            self.assertEqual(self.tick('2026-12-21T' + time), [], time)

    def test_permanent_error_does_not_block_other_reminders(self):
        self.quiet_digests()
        a, b = self.remind_at('10:00'), self.remind_at('10:01')
        self.api.fail = 400
        self.tick('2026-12-21T10:05')
        self.assertEqual([self.store.task(1, i)['reminded'] for i in (a, b)], [1, 1])

    def test_no_repeat_reminder_at_night(self):
        self.quiet_digests()
        self.remind_at('20:30')
        self.assertEqual(self.tick('2026-12-21T20:30'), ['🔔 Vaqti bo‘ldi'])
        self.assertEqual(len(self.tick('2026-12-21T22:31')), 1)
        self.assertEqual(self.tick('2026-12-22T02:31'), [])
        self.remind_at('02:00', '2026-12-23')  # Tungi vaqtni o'zi tanlagan bo'lsa — keladi.
        self.assertEqual(self.tick('2026-12-23T02:00'), ['🔔 Vaqti bo‘ldi'])

    def test_snooze_one_hour(self):
        self.quiet_digests()
        task = self.remind_at('10:00')
        with Clock(at('2026-12-21T10:05')):
            self.bot.remind()
            self.assertEqual(self.press('qsnz:%d' % task), 'Soat 11:05 da yana eslataman ⏰')
        self.assertEqual(self.tick('2026-12-21T11:04'), [])
        self.assertEqual(self.tick('2026-12-21T11:05'), ['⏰ Siz so‘ragan eslatma'])
        self.assertEqual(self.tick('2026-12-21T11:06'), [])

    def test_long_titles_fit_telegram_limit(self):
        for i in range(15):
            self.store.add(1, 'work', 'x' * 290, '2026-12-21', None, 'l%d' % i)
        self.assertEqual(len(self.tick('2026-12-21T08:00')), 1)
        self.assertEqual(len(self.tick('2026-12-21T21:00')), 1)

    def test_digest_hours_are_adjustable(self):
        self.store.add(1, 'work', 'Hisobot', '2026-12-21', None, 'a')
        self.assertEqual(self.press('set:morning:6'), 'Saqlandi ✅')
        self.press('set:evening:off')
        self.press('set:morning:3')  # Ro'yxatda yo'q soat qabul qilinmaydi.
        self.assertEqual(len(self.tick('2026-12-21T06:00')), 1)
        self.assertEqual(self.tick('2026-12-21T21:00'), [])


class RepeatTests(BotCase):
    def test_weekly_keeps_weekday_after_postpone(self):
        with Clock(at('2026-12-21T09:00')):
            i = self.store.add(1, 'work', 'Yig‘ilish', '2026-12-21', None, 'x', 'weekly')
            self.store.tomorrow(1, i, '2026-12-22')
        with Clock(at('2026-12-22T09:00')):
            self.store.complete(1, i, True)
        self.assertEqual(self.store.task(1, i)['day'], '2026-12-28')

    def test_monthly(self):
        self.assertTrue(valid_repeat('m:31'))
        for bad in ('m:0', 'm:32', 'm:', 'm:x', 'm:05'):
            self.assertFalse(valid_repeat(bad), bad)
        self.assertEqual(repeat_label('m:5'), 'Har oy, 5-sana')
        base = date(2027, 1, 31)
        self.assertEqual(next_occurrence('m:31', base, date(2027, 2, 1)), date(2027, 2, 28))
        self.assertEqual(next_occurrence('m:31', base, date(2027, 3, 1)), date(2027, 3, 31))
        self.assertEqual(next_occurrence('m:1', base, date(2027, 1, 2)), date(2027, 2, 1))
        self.assertFalse(fits('m:31', base, date(2027, 1, 30)))


class BotInputTests(BotCase):
    def test_human_dates_and_times(self):
        today = date(2026, 12, 22)  # seshanba
        for text, expected in (('Ertaga', '2026-12-23'), ('indin', '2026-12-24'), ('juma', '2026-12-25'), ('seshanba', '2026-12-29'),
                               ('25.12', '2026-12-25'), ('5.1', '2027-01-05'), ('25-dekabr', '2026-12-25'), ('3 yanvar', '2027-01-03'),
                               ('2027-02-01', '2027-02-01'), ('1.2.2027', '2027-02-01'), ('31.02', None), ('salom', None)):
            got = parse_day(text, today)
            self.assertEqual(got and got.isoformat(), expected, text)
        for text, expected in (('9', '09:00'), ('9:30', '09:30'), ('18.05', '18:05'), ('24', None), ('9:75', None), ('kech', None)):
            self.assertEqual(parse_clock(text), expected, text)

    def test_delete_and_restore(self):
        i = self.store.add(1, 'work', 'Hisobot', None, None, 'a')
        trash = self.store.delete(1, i)
        self.assertIsNone(self.store.task(1, i))
        self.assertFalse(self.store.restore(2, trash))  # Begona egaga tegishli emas.
        self.assertTrue(self.store.restore(1, trash))
        self.assertEqual(self.store.task(1, i)['title'], 'Hisobot')
        self.assertFalse(self.store.restore(1, trash))

    def test_deleted_number_is_never_reused(self):
        i = self.store.add(1, 'work', 'Eski odat', '2026-12-21', None, 'a', 'daily')
        self.store.delete(1, i)
        j = self.store.add(1, 'work', 'Yangi odat', '2026-12-21', None, 'b', 'daily')
        self.assertNotEqual(i, j)
        self.store.delete(1, j)
        with mock.patch('storage.now', lambda: at('2027-06-01T10:00')):
            self.store.delete(1, self.store.add(1, 'work', 'Uchinchi', None, None, 'c'))
            self.assertGreater(self.store.add(1, 'work', 'To‘rtinchi', None, None, 'd'), j)

    def test_split_again_only_after_steps_are_finished(self):
        i = self.store.add(1, 'work', 'Katta ish', None, None, 'a')
        with mock.patch('ai.split_task', return_value=['a', 'b']) as split:
            self.press('split:%d' % i)
            self.press('split:%d' % i)
            self.assertEqual((split.call_count, len(self.store.open_tasks(1))), (1, 3))
            for row in self.store.open_tasks(1):
                if row['id'] != i:
                    self.store.complete(1, row['id'], True)
            self.press('split:%d' % i)
        self.assertEqual(len(self.store.open_tasks(1)), 3)

    def test_voice_adds_every_task(self):
        task = {'category': 'personal', 'title': 'Shifokor', 'day': None, 'time': None, 'repeat': None, 'priority': 1}
        self.api.download = lambda file_id: b'ogg'
        with mock.patch('ai.available', return_value=True), \
                mock.patch('ai.parse_voice', return_value=[task, dict(task, title='Non olish', priority=2)]) as parse:
            self.say(voice={'file_id': 'f', 'duration': 5, 'mime_type': 'audio/ogg'})
        self.assertEqual(parse.call_args[0][:2], (b'ogg', 'audio/ogg'))
        self.assertEqual({r['title'] for r in self.store.open_tasks(1)}, {'Shifokor', 'Non olish'})
        with mock.patch('ai.available', return_value=True), mock.patch('ai.parse_voice', return_value=[]):
            self.say(voice={'file_id': 'f', 'duration': 5})
        self.assertIn('eshitilmadi', self.api.sent()[-1]['text'])

    def test_lists_replace_the_pressed_message(self):
        self.store.add(1, 'work', 'Hisobot', None, None, 'a')
        self.press('list:work:0', {'message_id': 7})
        self.assertEqual([m for m, _ in self.api.calls if m in ('sendMessage', 'editMessageText')], ['editMessageText'])

    def test_unexpected_error_does_not_stop_the_bot(self):
        with mock.patch.object(self.bot, 'handle', side_effect=RuntimeError('x')), mock.patch('traceback.print_exc'):
            run.handle(self.bot, self.store, {'message': {'from': {'id': 1}}})
        self.assertIn('xatolik', self.api.sent()[-1]['text'])


class MainLoopTests(BotCase):
    def test_survives_startup_outage_conflicts_and_failed_backup(self):
        script = {'getMe': [APIError('network'), {'username': 'b'}],
                  'getUpdates': [APIError(409), APIError(409), [], [], APIError(401)]}
        calls = []

        class API:
            def call(self, method, **kwargs):
                calls.append(method)
                step = script[method].pop(0) if script.get(method) else {}
                if isinstance(step, Exception):
                    raise step
                return step
        os.environ.update(BOT_TOKEN='1:abc')
        with mock.patch('run.ROOT', self.dir), mock.patch('run.Telegram', lambda token: API()), mock.patch('run.time.sleep'), \
                mock.patch('run.web.serve'), mock.patch('run.priority.worker'), mock.patch('builtins.print'), \
                mock.patch('run.backup.daily', side_effect=OSError('disk')) as daily:
            run.main()
        self.assertEqual((calls.count('getMe'), calls.count('getUpdates'), daily.call_count), (2, 5, 1))


class AITimeTests(unittest.TestCase):
    def test_hanging_ai_is_bounded(self):
        clock = [1000.0]

        def hang(model, body, timeout=60):
            clock[0] += timeout
            raise TimeoutError('t')
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'x'}), mock.patch.dict(ai._slow, clear=True), \
                mock.patch('ai.post', side_effect=hang), mock.patch('ai.time.sleep'), \
                mock.patch('ai.time.monotonic', side_effect=lambda: clock[0]):
            self.assertIsNone(ai.parse_task('x', at('2026-12-21T10:00')))
        self.assertLessEqual(clock[0] - 1000, 31)


class BackupTests(BotCase):
    def test_daily_copy_rotates(self):
        self.store.add(1, 'work', 'Hisobot', None, None, 'a')
        folder = self.dir / 'auto'
        self.assertTrue(backup.daily(self.store, folder, '2026-12-01'))
        self.assertFalse(backup.daily(self.store, folder, '2026-12-01'))
        for d in range(2, 12):
            backup.daily(self.store, folder, '2026-12-%02d' % d)
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual((len(names), names[0]), (backup.KEEP, 'rejam-2026-12-05.sqlite3'))
        copy = Store(folder / names[-1])
        self.assertEqual(copy.open_tasks(1)[0]['title'], 'Hisobot')
        copy.db.close()

    def test_export_has_no_secrets_and_restores(self):
        self.store.set('steps_token', 'MAXFIY')
        login = self.store.new_login(1)
        self.store.add(1, 'work', 'Hisobot', None, None, 'a')
        raw = backup.export(self.store, 1)
        self.assertNotIn(b'MAXFIY', raw)
        self.assertNotIn(login.encode(), raw)
        fresh = Store(self.dir / 'new.sqlite3')
        self.assertEqual((backup.restore(fresh, raw, 5), backup.restore(fresh, raw, 5)), (1, 0))
        self.assertEqual(fresh.open_tasks(5)[0]['title'], 'Hisobot')
        fresh.db.close()
        with self.assertRaises(ValueError):
            backup.restore(self.store, b'{}')


class ServerTests(unittest.TestCase):
    setUp, tearDown, call = test_web.WebTests.setUp, test_web.WebTests.tearDown, test_web.WebTests.call

    def test_headers_gzip_and_etag(self):
        def get(**headers):
            return urllib.request.urlopen(urllib.request.Request(self.base + '/', headers=headers))
        with get(**{'Accept-Encoding': 'gzip'}) as res:
            page, head = gzip.decompress(res.read()), res.headers
        self.assertIn(b'Rejam', page)
        self.assertEqual(head['X-Content-Type-Options'], 'nosniff')
        self.assertIn("script-src 'self' https://telegram.org 'sha256-", head['Content-Security-Policy'])
        self.assertNotIn("'unsafe-inline' https", head['Content-Security-Policy'])
        with self.assertRaises(urllib.error.HTTPError) as same:
            get(**{'If-None-Match': head['ETag']})
        self.assertEqual(same.exception.code, 304)

    def test_bad_content_length_is_refused_at_once(self):
        for path in ('/api/tasks', '/login', '/api/steps'):
            for length in ('-1', 'x', '99999999'):
                with socket.create_connection(self.server.server_address, timeout=5) as c:
                    c.sendall(('POST %s HTTP/1.0\r\nContent-Length: %s\r\n\r\n' % (path, length)).encode())
                    self.assertIn(b' 400 ', c.recv(100), (path, length))

    def test_health_follows_the_bot_loop(self):
        with mock.patch('web._beat', web.time.monotonic() - 601):
            self.assertEqual(self.call('/healthz')[0], 503)
        with mock.patch('web._beat', web.time.monotonic()):
            self.assertEqual(self.call('/healthz')[0], 200)

    def test_undo_after_done_and_delete(self):
        day = now().date()
        data = self.call('/api/tasks', {'key': 'k', 'title': 'Sport', 'category': 'personal', 'day': day.isoformat(), 'repeat': 'daily'})[1]
        task = data['tasks'][0]
        done = self.call('/api/tasks/%d' % task['id'], {'action': 'done'})[1]
        self.assertNotEqual(done['undo'], task['id'])
        back = self.call('/api/tasks/%d' % done['undo'], {'action': 'undo'})[1]
        self.assertEqual([(t['id'], t['day'], t['done']) for t in back['tasks']], [(task['id'], task['day'], task['done'])])
        gone = self.call('/api/tasks/%d' % task['id'], {'action': 'delete'})[1]
        self.assertEqual(gone['tasks'], [])
        self.assertEqual(len(self.call('/api/tasks/%d' % gone['undo'], {'action': 'restore'})[1]['tasks']), 1)
        self.assertEqual(self.call('/api/tasks/%d' % gone['undo'], {'action': 'restore'})[0], 400)

    def test_renaming_a_habit_keeps_todays_turn(self):
        moment = at('2026-12-21T10:00')
        with Clock(moment), mock.patch('web.now', lambda: moment):
            i = self.store.add(123, 'personal', 'Sport', '2026-12-21', at('2026-12-21T07:00').isoformat(), 'x', 'daily')
            self.call('/api/tasks/%d' % i, {'action': 'edit', 'title': 'Sport 30 daqiqa', 'category': 'personal',
                                            'day': '2026-12-21', 'time': '07:00', 'repeat': 'daily'})
        row = self.store.task(123, i)
        self.assertEqual((row['title'], row['day']), ('Sport 30 daqiqa', '2026-12-21'))

    def test_archive_is_sent_in_parts(self):
        with self.store.db:
            self.store.db.executemany("INSERT INTO tasks (owner,category,title,done,done_at,source) VALUES (123,'work',?,1,?,?)",
                                      [('Ish %d' % i, '2026-10-01T10:00:%02d' % (i % 60), 'o%d' % i) for i in range(web.ARCHIVE + 50)])
        self.assertEqual(len(self.call('/api/tasks')[1]['tasks']), web.ARCHIVE)
        self.assertEqual(len(self.call('/api/tasks?archive=1000')[1]['tasks']), web.ARCHIVE + 50)


if __name__ == '__main__':
    unittest.main()
