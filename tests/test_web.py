import hashlib
import hmac
import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

import web
from storage import Store, now


def signed(token, user_id, auth_date=None):
    fields = {'auth_date': str(int(auth_date or time.time())), 'query_id': 'q',
              'user': json.dumps({'id': user_id, 'first_name': 'Test'})}
    payload = '\n'.join('%s=%s' % kv for kv in sorted(fields.items()))
    secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()
    fields['hash'] = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class AuthTests(unittest.TestCase):
    def test_valid_forged_and_expired(self):
        check = web.telegram_auth('1:abc')
        self.assertEqual(check(signed('1:abc', 123)), 123)
        self.assertIsNone(check(signed('1:other', 123)))
        self.assertIsNone(check(signed('1:abc', 123).replace('123', '124')))
        self.assertIsNone(check(signed('1:abc', 123, time.time() - 8 * 86400)))
        self.assertIsNone(check(''))


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'test.sqlite3'
        self.store = Store(self.path)
        self.store.set('owner', 123)
        self.server = web.serve(self.path, web.telegram_auth('1:abc'), '127.0.0.1', 0, 'testbot')
        self.base = 'http://127.0.0.1:%s' % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.db.close()
        self.temp.cleanup()

    def call(self, path, body=None, user=123):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={'X-Init-Data': signed('1:abc', user) if user else ''})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_page_and_health(self):
        with urllib.request.urlopen(self.base + '/') as res:
            self.assertIn(b'Rejam', res.read())
        self.assertEqual(self.call('/healthz', user=None), (200, {'ok': True}))

    def test_add_edit_done_delete(self):
        day = (now().date() + timedelta(days=1)).isoformat()
        status, data = self.call('/api/tasks', {'key': 'k1', 'title': ' Hisobot ', 'category': 'work', 'day': day, 'time': '09:30'})
        self.assertEqual(status, 200)
        self.call('/api/tasks', {'key': 'k1', 'title': 'Hisobot', 'category': 'work', 'day': day})
        self.assertEqual(len(data['tasks']), 1)
        task = data['tasks'][0]
        self.assertEqual((task['title'], task['time'], task['done']), ('Hisobot', '09:30', False))
        self.assertEqual(len(self.store.tasks(123)), 1)

        status, data = self.call('/api/tasks/%s' % task['id'], {'action': 'edit', 'title': 'Oila bilan kechki ovqat',
                                                               'category': 'family', 'day': None})
        self.assertEqual(status, 200)
        self.assertEqual((data['tasks'][0]['category'], data['tasks'][0]['day'], data['tasks'][0]['time']), ('family', None, None))

        status, data = self.call('/api/tasks/%s' % task['id'], {'action': 'done'})
        self.assertTrue(data['tasks'][0]['done'])
        status, data = self.call('/api/tasks/%s' % task['id'], {'action': 'delete'})
        self.assertEqual(data['tasks'], [])

    def test_validation(self):
        past = (now().date() - timedelta(days=1)).isoformat()
        cases = [{'title': '', 'category': 'work'}, {'title': 'x', 'category': 'nope'},
                 {'title': 'x', 'category': 'work', 'time': '10:00'},
                 {'title': 'x', 'category': 'work', 'day': past, 'time': '10:00'},
                 {'title': 'x' * 301, 'category': 'work'}]
        for body in cases:
            self.assertEqual(self.call('/api/tasks', body)[0], 400, body)
        self.assertEqual(self.call('/api/tasks/99', {'action': 'done'})[0], 400)

    def test_edit_resets_reminder_only_when_changed(self):
        day = (now().date() + timedelta(days=1)).isoformat()
        _, data = self.call('/api/tasks', {'title': 'a', 'category': 'work', 'day': day, 'time': '10:00'})
        task_id = data['tasks'][0]['id']
        self.store.mark_reminded(task_id)
        self.call('/api/tasks/%s' % task_id, {'action': 'edit', 'title': 'b', 'category': 'work', 'day': day, 'time': '10:00'})
        self.assertEqual(self.store.task(123, task_id)['reminded'], 1)
        self.call('/api/tasks/%s' % task_id, {'action': 'edit', 'title': 'b', 'category': 'work', 'day': day, 'time': '11:00'})
        self.assertEqual(self.store.task(123, task_id)['reminded'], 0)

    def raw(self, path, data=None, headers=None):
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        opener = urllib.request.build_opener(NoRedirect)
        try:
            res = opener.open(req)
        except urllib.error.HTTPError as exc:
            res = exc
        return res.status if hasattr(res, 'status') else res.code, res.headers, res.read()

    def test_static_files(self):
        for path in ('/manifest.webmanifest', '/sw.js', '/icon-192.png', '/icon-512.png', '/apple-touch-icon.png'):
            self.assertEqual(self.raw(path)[0], 200, path)
        self.assertEqual(self.raw('/../run.py')[0], 404)

    def test_site_login_session_and_logout(self):
        code = self.store.new_login(123)
        status, _, body = self.raw('/login?code=' + code)
        self.assertEqual(status, 200)
        self.assertIn(code.encode(), body)
        self.assertEqual(self.store.use_login('wrong'), None)
        status, headers, _ = self.raw('/login', ('code=' + code).encode())
        self.assertEqual(status, 303)
        cookie = headers['Set-Cookie'].split(';')[0]
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        # Havola ikkinchi marta ishlamaydi.
        self.assertEqual(self.raw('/login', ('code=' + code).encode())[0], 400)
        site = {'Cookie': cookie, 'X-Rejam': '1'}
        status, _, body = self.raw('/api/tasks', json.dumps({'title': 'Saytdan', 'category': 'family'}).encode(), site)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['tasks'][0]['title'], 'Saytdan')
        # Maxsus sarlavhasiz (boshqa saytdan) cookie ishlamaydi.
        self.assertEqual(self.raw('/api/tasks', headers={'Cookie': cookie})[0], 401)
        self.raw('/api/logout', b'', site)
        self.assertEqual(self.raw('/api/tasks', headers=site)[0], 401)

    def test_unknown_browser_gets_login_hint(self):
        status, _, body = self.raw('/api/tasks', headers={'X-Rejam': '1'})
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)['bot'], 'testbot')

    def test_session_of_other_user_is_rejected(self):
        token = self.store.use_login(self.store.new_login(999))
        self.assertEqual(self.raw('/api/tasks', headers={'Cookie': 'rejam_session=' + token, 'X-Rejam': '1'})[0], 403)

    def test_repeating_task_via_app(self):
        today = now().date().isoformat()
        status, data = self.call('/api/tasks', {'title': 'Kitob o‘qish', 'category': 'personal', 'day': today, 'repeat': 'daily'})
        self.assertEqual(status, 200)
        task = data['tasks'][0]
        self.assertEqual((task['repeat'], task['day']), ('daily', today))
        status, data = self.call('/api/tasks/%s' % task['id'], {'action': 'done'})
        live = [t for t in data['tasks'] if not t['done']][0]
        self.assertEqual(live['day'], (now().date() + timedelta(days=1)).isoformat())
        self.assertEqual(len([t for t in data['tasks'] if t['done']]), 1)
        # Ertangi navbatni bugun bajarib bo'lmaydi.
        self.assertEqual(self.call('/api/tasks/%s' % task['id'], {'action': 'done'})[0], 400)
        self.assertEqual(self.call('/api/tasks', {'title': 'x', 'category': 'work', 'repeat': 'hourly'})[0], 400)

    def test_only_owner(self):
        task_id = self.store.add(123, 'work', 'Maxfiy', None, None, 's')
        self.assertEqual(self.call('/api/tasks', user=999)[0], 403)
        self.assertEqual(self.call('/api/tasks', user=None)[0], 401)
        self.assertEqual(self.call('/api/tasks/%s' % task_id, {'action': 'delete'}, user=999)[0], 403)
        self.assertIsNotNone(self.store.task(123, task_id))
        self.store.set('owner', '')
        self.assertEqual(self.call('/api/tasks')[0], 403)


if __name__ == '__main__':
    unittest.main()
