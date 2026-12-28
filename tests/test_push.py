import json
import sqlite3
import struct
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import web
import webpush
from bot import Bot
from storage import Store, now
from test_web import signed

if webpush.AVAILABLE:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'test.sqlite3'

    def tearDown(self):
        self.temp.cleanup()

    def test_old_database_gets_done_at(self):
        db = sqlite3.connect(str(self.path))
        db.execute('''CREATE TABLE tasks (id INTEGER PRIMARY KEY, owner INTEGER NOT NULL, category TEXT NOT NULL,
            title TEXT NOT NULL, day TEXT, reminder TEXT, reminded INTEGER NOT NULL DEFAULT 0,
            done INTEGER NOT NULL DEFAULT 0, source TEXT UNIQUE NOT NULL)''')
        db.execute("INSERT INTO tasks (owner, category, title, done, source) VALUES (1, 'work', 'Eski', 1, 'a')")
        db.commit()
        db.close()
        store = Store(self.path)
        self.assertIsNone(store.task(1, 1)['done_at'])
        store.db.close()

    def test_done_at_set_kept_and_cleared(self):
        store = Store(self.path)
        task = store.add(1, 'work', 'Hisobot', None, None, 's')
        store.complete(1, task, True)
        first = store.task(1, task)['done_at']
        self.assertEqual(first[:10], now().date().isoformat())
        store.complete(1, task, True)
        self.assertEqual(store.task(1, task)['done_at'], first)
        store.complete(1, task, False)
        self.assertIsNone(store.task(1, task)['done_at'])
        store.db.close()

    def test_bot_archive_newest_first_with_dates(self):
        store = Store(self.path)
        store.set('owner', 1)
        a, b = store.add(1, 'work', 'Birinchi', None, None, 'a'), store.add(1, 'family', 'Ikkinchi', None, None, 'b')
        store.complete(1, a, True)
        store.db.execute("UPDATE tasks SET done_at='2026-01-02T10:00:00+05:00' WHERE id=?", (a,))
        store.db.commit()
        store.complete(1, b, True)
        api = mock.Mock()
        Bot(api, store).handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'}, 'text': '🗂 Arxiv'}})
        text = api.call.call_args[1]['text']
        self.assertLess(text.index('Ikkinchi'), text.index('Birinchi'))
        self.assertIn('✅ bugun', text)
        self.assertIn('✅ 2-yanvar', text)
        store.db.close()


@unittest.skipUnless(webpush.AVAILABLE, 'cryptography o‘rnatilmagan')
class PushCryptoTests(unittest.TestCase):
    def receiver(self):
        key = ec.generate_private_key(ec.SECP256R1())
        auth = b'0123456789abcdef'
        return key, webpush.b64e(webpush.point(key.public_key())), webpush.b64e(auth), auth

    def test_encrypt_round_trip(self):
        # Brauzer tomonining shifrni ochishi (RFC 8291) bilan tekshiramiz.
        key, p256dh, auth_b64, auth = self.receiver()
        blob = webpush.encrypt(b'{"title":"Salom"}', p256dh, auth_b64)
        salt, rs, idlen = blob[:16], struct.unpack('>I', blob[16:20])[0], blob[20]
        sender = blob[21:21 + idlen]
        self.assertEqual(rs, 4096)
        shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))
        receiver_pub = webpush.b64d(p256dh)
        ikm = webpush.hkdf(auth, b'WebPush: info\x00' + receiver_pub + sender, 32, shared)
        cek = webpush.hkdf(salt, b'Content-Encoding: aes128gcm\x00', 16, ikm)
        nonce = webpush.hkdf(salt, b'Content-Encoding: nonce\x00', 12, ikm)
        plain = AESGCM(cek).decrypt(nonce, blob[21 + idlen:], None)
        self.assertEqual(plain, b'{"title":"Salom"}\x02')

    def test_vapid_header_is_signed(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'k.sqlite3')
            key = webpush.vapid_key(store)
            self.assertEqual(webpush.public_key(store), webpush.public_key(store))
            header = webpush.vapid_header(key, 'https://fcm.googleapis.com/fcm/send/abc', 'https://rejam.example')
            token = header.split('t=')[1].split(',')[0]
            head, claims, sig = token.split('.')
            raw = webpush.b64d(sig)
            key.public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], 'big'), int.from_bytes(raw[32:], 'big')),
                                    (head + '.' + claims).encode(), ec.ECDSA(hashes.SHA256()))
            self.assertEqual(json.loads(webpush.b64d(claims))['aud'], 'https://fcm.googleapis.com')
            self.assertIn('k=' + webpush.public_key(store), header)
            store.db.close()

    def test_gone_subscription_is_removed(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / 'k.sqlite3')
            _, p256dh, auth, _ = self.receiver()
            store.add_push(1, 'https://push.example/x', json.dumps({'endpoint': 'https://push.example/x',
                                                                   'keys': {'p256dh': p256dh, 'auth': auth}}))
            gone = urllib.error.HTTPError('https://push.example/x', 410, 'Gone', {}, None)
            with mock.patch('urllib.request.urlopen', side_effect=gone):
                self.assertEqual(webpush.send(store, 1, {'title': 'x'}, 'https://rejam.example'), 0)
            self.assertEqual(store.push_subs(1), [])
            store.db.close()


@unittest.skipUnless(webpush.AVAILABLE, 'cryptography o‘rnatilmagan')
class PushWebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'test.sqlite3'
        self.store = Store(self.path)
        self.store.set('owner', 123)
        self.server = web.serve(self.path, web.telegram_auth('1:abc'), '127.0.0.1', 0, 'testbot', 'https://rejam.example')
        self.base = 'http://127.0.0.1:%s' % self.server.server_address[1]
        key = ec.generate_private_key(ec.SECP256R1())
        self.sub = {'endpoint': 'https://push.example/abc', 'keys': {
            'p256dh': webpush.b64e(webpush.point(key.public_key())), 'auth': webpush.b64e(b'0123456789abcdef')}}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.db.close()
        self.temp.cleanup()

    def call(self, path, body=None, user=123):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={'X-Init-Data': signed('1:abc', user)})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_key_subscribe_welcome_and_unsubscribe(self):
        status, data = self.call('/api/tasks')
        self.assertEqual(len(webpush.b64d(data['push'])), 65)
        with mock.patch('webpush.send', return_value=1) as send:
            self.assertEqual(self.call('/api/push', {'action': 'subscribe', 'subscription': self.sub})[0], 200)
            self.call('/api/push', {'action': 'subscribe', 'quiet': True, 'subscription': self.sub})
        self.assertEqual(send.call_count, 1)  # Faqat birinchi yoqishda sinov xabari.
        self.assertEqual(len(self.store.push_subs(123)), 1)
        self.call('/api/push', {'action': 'unsubscribe', 'subscription': self.sub})
        self.assertEqual(self.store.push_subs(123), [])

    def test_bad_subscription_and_stranger_rejected(self):
        bad = dict(self.sub, endpoint='http://169.254.169.254/latest')
        self.assertEqual(self.call('/api/push', {'action': 'subscribe', 'subscription': bad})[0], 400)
        self.assertEqual(self.call('/api/push', {'action': 'subscribe', 'subscription': self.sub}, user=999)[0], 403)
        self.assertEqual(self.store.push_subs(123), [])

    def test_reminder_goes_to_phone_too(self):
        past = (now().replace(microsecond=0)).isoformat()
        self.store.add(123, 'career', 'Rezyume', now().date().isoformat(), past, 'r')
        sent = []
        self.store.set('morning_day', now().date().isoformat())
        self.store.set('evening_day', now().date().isoformat())
        Bot(mock.Mock(), self.store, 'https://rejam.example', lambda owner, msg: sent.append((owner, msg))).remind()
        self.assertEqual(sent, [(123, {'title': '🔔 Rezyume', 'body': '📈 Karyera'})])


if __name__ == '__main__':
    unittest.main()
