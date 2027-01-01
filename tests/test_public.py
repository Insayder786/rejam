"""Ommaviy rejim: taklif bilan kirish, odamlarning bir-biridan ajratilgani, AI chegarasi va chiqarish."""
import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import priority
import run
import web
from bot import Bot
from storage import TZ, Store, now
from telegram_api import APIError
from test_web import signed

ADMIN, ALI, VALI, BEGONA = 100, 201, 302, 999
PUBLIC = {'REJAM_PUBLIC': '1', 'REJAM_STEPS': '0', 'REJAM_CONTENT': '0', 'GEMINI_API_KEY': ''}


class FakeAPI:
    def __init__(self):
        self.calls, self.fail = [], {}

    def call(self, method, **kwargs):
        if method == 'sendMessage' and kwargs['chat_id'] in self.fail:
            raise self.fail[kwargs['chat_id']]
        self.calls.append((method, kwargs))
        return True

    def texts(self, chat):
        return [k['text'] for m, k in self.calls if m in ('sendMessage', 'editMessageText') and k['chat_id'] == chat]


class PublicCase(unittest.TestCase):
    env = PUBLIC

    def setUp(self):
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'test.sqlite3'
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.store.set('owner', ADMIN)
        self.api = FakeAPI()
        self.bot = Bot(self.api, self.store, 'https://example.test', username='sinov_bot')

    def say(self, who, text, name='Ali'):
        self.bot.handle({'message': {'from': {'id': who, 'first_name': name}, 'chat': {'id': who, 'type': 'private'}, 'text': text}})

    def press(self, who, data):
        self.bot.handle({'callback_query': {'id': 'cb', 'from': {'id': who}, 'data': data,
                                            'message': {'message_id': 5, 'chat': {'id': who, 'type': 'private'}}}})

    def code(self):
        self.say(ADMIN, '/taklif')
        return re.search(r'https://t\.me/sinov_bot\?start=([\w-]+)', self.api.texts(ADMIN)[-1])[1]

    def let_in(self, who, name='Ali'):
        self.say(who, '/start ' + self.code(), name)

    def task(self, who, title, **more):
        return self.store.add(who, 'work', title, more.get('day', now().date().isoformat()), more.get('reminder'), title + str(who))


class EntryTests(PublicCase):
    def test_stranger_is_refused_everywhere(self):
        for text in ('/start', 'salom', '/start xato-kod', '/taklif', '/odamlar', '/zaxira', '/sayt', '/start sayt'):
            self.say(BEGONA, text)
            self.assertIn('🔒', self.api.texts(BEGONA)[-1])
        self.press(BEGONA, 'list:all:0')
        self.assertEqual(self.store.people(), [ADMIN])
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0], 0)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM logins').fetchone()[0], 0)

    def test_invite_works_once(self):
        code = self.code()
        self.say(ALI, '/start ' + code)
        self.assertIn('Google', ' '.join(self.api.texts(ALI)))
        self.say(VALI, '/start ' + code, 'Vali')
        self.assertEqual(self.store.people(), [ADMIN, ALI])
        self.assertIn('ishlatilgan', self.api.texts(VALI)[-1])
        self.assertNotIn(code, str([tuple(r) for r in self.store.db.execute('SELECT * FROM invites')]))

    def test_invite_expires_and_insiders_do_not_burn_it(self):
        code = self.code()
        self.say(ADMIN, '/start ' + code)
        with mock.patch('storage.now', return_value=now() + timedelta(days=8)):
            self.assertFalse(self.store.join(ALI, code, 'Ali'))
        self.assertTrue(self.store.join(ALI, code, 'Ali'))

    def test_only_admin_invites_and_removes(self):
        self.let_in(ALI)
        self.let_in(VALI, 'Vali')
        self.say(ALI, '/taklif')
        self.say(ALI, '/odamlar')
        self.assertFalse([t for t in self.api.texts(ALI) if 't.me' in t or 'Vali' in t])
        self.press(ALI, 'memdel:%d' % VALI)
        self.press(ALI, 'mem:%d' % VALI)
        self.assertIn(VALI, self.store.people())

    def test_remove_closes_bot_app_and_browser_but_keeps_tasks(self):
        self.let_in(ALI)
        self.task(ALI, 'Hisobot')
        session = self.store.use_login(self.store.new_login(ALI))
        self.say(ADMIN, '/odamlar')
        self.assertIn('Ali', self.api.texts(ADMIN)[-1])
        self.press(ADMIN, 'mem:%d' % ALI)
        self.assertIn(ALI, self.store.people())  # Avval tasdiq so'raladi.
        self.press(ADMIN, 'memdel:%d' % ALI)
        self.assertEqual(self.store.people(), [ADMIN])
        self.assertIsNone(self.store.session_owner(session))
        self.say(ALI, 'Yangi ish')
        self.assertIn('🔒', self.api.texts(ALI)[-1])
        self.let_in(ALI)
        self.assertEqual([r['title'] for r in self.store.open_tasks(ALI)], ['Hisobot'])

    def test_admin_cannot_be_removed(self):
        self.press(ADMIN, 'memdel:%d' % ADMIN)
        self.assertTrue(self.store.allowed(ADMIN))


class SeparationTests(PublicCase):
    def setUp(self):
        super().setUp()
        self.let_in(ALI)
        self.let_in(VALI, 'Vali')
        self.api.calls.clear()

    def test_drafts_and_settings_do_not_mix(self):
        self.say(ALI, 'Ali ishi')
        self.say(VALI, 'Vali ishi')
        for who, title in ((ALI, 'Ali ishi'), (VALI, 'Vali ishi')):
            self.press(who, 'draft:%s:cat:work' % self.bot.draft(who)['id'])
            self.press(who, 'draft:%s:day:today' % self.bot.draft(who)['id'])
            self.press(who, 'draft:%s:reminder:none' % self.bot.draft(who)['id'])
            self.assertEqual([r['title'] for r in self.store.open_tasks(who)], [title])
        self.press(ALI, 'set:morning:6')
        self.assertEqual([self.bot.hour(p, 'morning') for p in (ADMIN, ALI, VALI)], [8, 6, 8])

    def test_buttons_cannot_touch_someone_elses_task(self):
        task = self.task(VALI, 'Maxfiy ish')
        for data in ('task:%d', 'done:%d', 'del:%d', 'qdone:%d', 'tomorrow:%d', 'prio:%d:1', 'split:%d', 'qsnz:%d'):
            self.press(ALI, data % task)
        row = self.store.task(VALI, task)
        self.assertEqual((row['done'], row['prio_by'], row['snooze']), (0, 'rule', None))
        self.assertNotIn('Maxfiy', str(self.api.calls))

    def test_everyone_gets_own_digests_once(self):
        morning = datetime(2027, 1, 5, 8, 1, tzinfo=TZ)
        for who in (ADMIN, ALI, VALI):
            self.task(who, 'Ish-%d' % who, day='2027-01-05')
        with mock.patch('bot.now', return_value=morning), mock.patch('storage.now', return_value=morning):
            self.bot.remind()
            self.bot.remind()
        evening = morning.replace(hour=21)
        with mock.patch('bot.now', return_value=evening), mock.patch('storage.now', return_value=evening):
            self.bot.remind()
            self.bot.remind()
        for who in (ADMIN, ALI, VALI):
            texts = self.api.texts(who)
            self.assertEqual(len(texts), 2)
            self.assertTrue(all(re.findall(r'Ish-(\d+)', t) == [str(who)] for t in texts), texts)

    def test_removed_person_gets_no_reminders(self):
        self.task(ALI, 'Qo‘ng‘iroq', reminder=(now() - timedelta(minutes=1)).isoformat())
        self.store.remove_member(ALI)
        self.bot.remind()
        self.assertEqual(self.api.texts(ALI), [])

    def test_close_day_before_own_repeats_move(self):
        self.store.add(ALI, 'work', 'Sport', '2027-01-04', None, 'sport', 'daily')
        with mock.patch('bot.now', return_value=datetime(2027, 1, 5, 7, 0, tzinfo=TZ)):
            self.bot.remind_person(VALI)
            self.bot.remind_person(ALI)
        self.assertEqual(self.store.missed_by_day(ALI, '2027-01-01'), {'2027-01-04': 1})

    def test_no_content_or_steps(self):
        for text in ('/help', '/sozlamalar', '/kontent', '/qadam', '/start'):
            self.say(ALI, text)
        seen = json.dumps(self.api.calls, ensure_ascii=False).lower()
        self.assertNotIn('kontent', seen)
        self.assertNotIn('qadamlar:', seen)
        self.assertNotIn('/taklif', seen)


class AiTests(PublicCase):
    env = dict(PUBLIC, GEMINI_API_KEY='sinov', REJAM_AI_LIMIT='2')

    def test_daily_limit_is_per_person(self):
        self.let_in(ALI)
        self.let_in(VALI, 'Vali')
        with mock.patch('ai.parse_task', return_value={'title': 'Ish', 'category': 'work'}) as asked:
            for _ in range(3):
                self.say(ALI, 'ish bor')
            self.assertEqual(asked.call_count, 2)
            self.assertTrue(any('kuniga 2 ta' in t for t in self.api.texts(ALI)))
            self.say(VALI, 'ish bor')
            self.assertEqual(asked.call_count, 3)
        with mock.patch('storage.now', return_value=now() + timedelta(days=1)):
            self.assertTrue(self.store.ai_take(ALI))

    def test_priorities_asked_separately(self):
        self.let_in(ALI)
        a, b = self.task(ALI, 'Ali ishi'), self.task(ADMIN, 'Mening ishim')
        fake = mock.Mock(rate_priorities=mock.Mock(side_effect=lambda rows: {r['id']: 1 for r in rows}))
        self.assertEqual(priority.rate_pending(self.store, fake), 2)
        self.assertEqual(sorted([r['id'] for r in c[0][0]] for c in fake.rate_priorities.call_args_list), sorted([[a], [b]]))

    def test_personal_bot_has_no_limit(self):
        with mock.patch.dict(os.environ, {'REJAM_PUBLIC': '0'}):
            self.assertTrue(all(self.store.ai_take(ADMIN) for _ in range(50)))
            self.store.join(ALI, self.store.invite(), 'Ali')
            self.assertFalse(self.store.allowed(ALI))  # Shaxsiy botga taklif bilan ham kirib bo'lmaydi.
            self.assertEqual(self.store.people(), [ADMIN])


class AppTests(PublicCase):
    def setUp(self):
        super().setUp()
        self.server = web.serve(self.path, web.telegram_auth('1:abc'), '127.0.0.1', 0, 'sinov_bot')
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.let_in(ALI)
        self.let_in(VALI, 'Vali')

    def call(self, path, body=None, user=ALI):
        req = urllib.request.Request('http://127.0.0.1:%d%s' % (self.server.server_address[1], path),
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'X-Init-Data': signed('1:abc', user)})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_each_sees_only_own_tasks(self):
        # Ikki kishining ilovasi tasodifan bir xil kalit yuborsa ham, ikkala vazifa saqlanadi.
        for who in (ALI, VALI):
            self.call('/api/tasks', {'key': 'bir-xil', 'title': 'Ish-%d' % who, 'category': 'work'}, who)
        for who in (ALI, VALI):
            self.assertEqual([t['title'] for t in self.call('/api/tasks', user=who)[1]['tasks']], ['Ish-%d' % who])
        other = self.store.open_tasks(VALI)[0]['id']
        for action in ('done', 'delete', 'tomorrow', 'split', 'priority'):
            self.assertEqual(self.call('/api/tasks/%d' % other, {'action': action})[0], 400)
        self.assertEqual(len(self.store.open_tasks(VALI)), 1)
        gone = self.store.delete(VALI, other)
        self.assertEqual(self.call('/api/tasks/%d' % gone, {'action': 'restore'})[0], 400)

    def test_coach_is_personal(self):
        self.store.set_mine(VALI, 'ai_morning', json.dumps({'day': now().date().isoformat(), 'focus': [1], 'message': 'Valiga'}))
        self.assertIsNone(self.call('/api/tasks')[1]['coach']['text'])
        self.assertEqual(self.call('/api/tasks', user=VALI)[1]['coach']['text'], 'Valiga')

    def test_strangers_removed_and_hidden_parts(self):
        status, data = self.call('/api/tasks')
        self.assertEqual((status, data['content'], data['steps']), (200, None, None))
        for path in ('/api/content', '/api/brands', '/api/steps'):
            self.assertEqual(self.call(path, {})[0], 404)
        self.assertEqual(self.call('/api/tasks', user=BEGONA)[0], 403)
        self.store.remove_member(ALI)
        self.assertEqual(self.call('/api/tasks')[0], 403)


class CrewTests(PublicCase):
    def test_slow_or_failing_person_does_not_block_others(self):
        self.let_in(ALI)
        self.let_in(VALI, 'Vali')
        self.assertNotEqual(ALI % run.CREW, VALI % run.CREW)
        self.api.calls.clear()
        free = threading.Event()
        self.addCleanup(free.set)
        plain = self.api.call

        def call(method, **kwargs):
            if method == 'sendMessage' and kwargs['chat_id'] == ALI:
                free.wait(10)
            if method == 'sendMessage' and kwargs['chat_id'] == ADMIN:
                raise APIError(403)
            return plain(method, **kwargs)
        self.api.call = call
        give = run.crew(lambda: Bot(self.api, Store(self.path), username='sinov_bot'))
        for who in (ADMIN, ALI, VALI, VALI):
            give({'message': {'from': {'id': who}, 'chat': {'id': who, 'type': 'private'}, 'text': '/help'}})
        end = time.monotonic() + 5
        while len(self.api.texts(VALI)) < 2 and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(len(self.api.texts(VALI)), 2)
        self.assertEqual(self.api.texts(ALI), [])
        free.set()
        while not self.api.texts(ALI) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(len(self.api.texts(ALI)), 1)


if __name__ == '__main__':
    unittest.main()
