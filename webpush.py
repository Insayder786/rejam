"""Saytdan o'rnatilgan ilovaga telefon eslatmalari (Web Push, RFC 8291 + VAPID).

Faqat `cryptography` kerak. U o'rnatilmagan bo'lsa, eslatmalar Telegram orqali kelaveradi.
"""
import base64
import json
import os
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    AVAILABLE = True
except ImportError:
    AVAILABLE = False


def b64e(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def b64d(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def hkdf(salt, info, length, ikm):
    return HKDF(hashes.SHA256(), length, salt, info).derive(ikm)


def point(key):
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def vapid_key(store):
    """Server kaliti bir marta yaratilib bazada saqlanadi; obunalar shu kalitga bog'lanadi."""
    if not AVAILABLE:
        return None
    pem = store.get('vapid_private')
    if not pem:
        fresh = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        pem = store.setdefault('vapid_private', fresh.decode())
    return serialization.load_pem_private_key(pem.encode(), None)


def public_key(store):
    key = vapid_key(store)
    return b64e(point(key.public_key())) if key else None


def encrypt(payload, p256dh, auth):
    """Xabarni faqat shu qurilma ocha oladigan qilib shifrlaydi (aes128gcm)."""
    receiver = b64d(p256dh)
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    sender = point(ephemeral.public_key())
    shared = ephemeral.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver))
    ikm = hkdf(b64d(auth), b'WebPush: info\x00' + receiver + sender, 32, shared)
    salt = os.urandom(16)
    cek = hkdf(salt, b'Content-Encoding: aes128gcm\x00', 16, ikm)
    nonce = hkdf(salt, b'Content-Encoding: nonce\x00', 12, ikm)
    body = AESGCM(cek).encrypt(nonce, payload + b'\x02', None)
    return salt + struct.pack('>IB', 4096, len(sender)) + sender + body


def vapid_header(key, endpoint, subject):
    url = urlsplit(endpoint)
    head = b64e(json.dumps({'typ': 'JWT', 'alg': 'ES256'}).encode())
    claims = b64e(json.dumps({'aud': '%s://%s' % (url.scheme, url.netloc),
                              'exp': int(time.time()) + 12 * 3600, 'sub': subject}).encode())
    r, s = decode_dss_signature(key.sign((head + '.' + claims).encode(), ec.ECDSA(hashes.SHA256())))
    token = head + '.' + claims + '.' + b64e(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))
    return 'vapid t=%s, k=%s' % (token, b64e(point(key.public_key())))


def valid_subscription(sub):
    try:
        keys = sub['keys']
        return (str(sub['endpoint']).startswith('https://') and len(sub['endpoint']) < 1000
                and len(b64d(keys['p256dh'])) == 65 and len(b64d(keys['auth'])) == 16)
    except (KeyError, TypeError, ValueError):
        return False


def send(store, owner, message, subject):
    """Egasining barcha o'rnatilgan ilovalariga yuboradi. Nechta qurilmaga yetganini qaytaradi."""
    key = vapid_key(store)
    if not key:
        return 0
    sent = 0
    for row in store.push_subs(owner):
        sub = json.loads(row['data'])
        req = urllib.request.Request(sub['endpoint'], method='POST',
            data=encrypt(json.dumps(message, ensure_ascii=False).encode(), sub['keys']['p256dh'], sub['keys']['auth']),
            headers={'Authorization': vapid_header(key, sub['endpoint'], subject), 'TTL': '86400',
                     'Content-Encoding': 'aes128gcm', 'Content-Type': 'application/octet-stream', 'Urgency': 'high'})
        try:
            with urllib.request.urlopen(req, timeout=15):
                sent += 1
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                store.delete_push(row['endpoint'])  # Ilova o'chirilgan yoki ruxsat bekor qilingan.
        except (urllib.error.URLError, OSError):
            pass
    return sent
