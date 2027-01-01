"""Telegram Mini App: sahifa va JSON API. Bot bilan bitta bazadan foydalanadi."""
import base64
import gzip
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import traceback
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from http.cookies import SimpleCookie
from urllib.parse import parse_qsl, quote, urlsplit

import ai
import content
import habits
import insights
import steps
import webpush
from bot import AI_SPENT, CATEGORIES
from storage import TZ, Store, ai_limit, next_occurrence, now, public, valid_repeat

WEBAPP = Path(__file__).resolve().parent / 'webapp'
PAGE = WEBAPP / 'index.html'
# Saytni telefonga ilova sifatida o'rnatish uchun fayllar (PWA).
STATIC = {'/manifest.webmanifest': 'application/manifest+json', '/sw.js': 'text/javascript; charset=utf-8',
          '/icon-192.png': 'image/png', '/icon-512.png': 'image/png', '/apple-touch-icon.png': 'image/png'}
COOKIE = 'rejam_session'
ARCHIVE = 300  # Ilovaga birdaniga yuboriladigan bajarilgan ishlar; qolgani «Yana ko'rsatish» bilan.
_beat = None


def beat():
    """Bot aylanishi tirikligini bildiradi: /healthz shu belgiga qaraydi."""
    global _beat
    _beat = time.monotonic()


def security_headers():
    """Sahifada faqat o'z skriptimiz (xeshi bo'yicha) va Telegram kutubxonasi ishlaydi; begona sayt ichida ochilmaydi."""
    scripts = re.findall(r'<script>(.*?)</script>', PAGE.read_text(encoding='utf-8'), re.S)
    hashes = ' '.join("'sha256-%s'" % base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() for s in scripts)
    return {
        'Content-Security-Policy': "default-src 'self'; script-src 'self' https://telegram.org " + hashes +
        "; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org",
        'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
        'Strict-Transport-Security': 'max-age=31536000'}


LOGIN_PAGE = '''<!doctype html><html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Rejam — kirish</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f2f3f7;color:#16181d;
font:16px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;padding:16px;box-sizing:border-box}
@media(prefers-color-scheme:dark){body{background:#111216;color:#eceef3}.c{background:#1c1e24!important}}
.c{box-sizing:border-box;background:#fff;border-radius:20px;padding:28px 22px;max-width:360px;width:100%%;text-align:center}
h1{margin:0 0 8px;font-size:24px}p{margin:0 0 20px;color:#8a8f9c}
button,a.b{display:block;width:100%%;height:52px;line-height:52px;border:0;border-radius:14px;background:#2f7cf6;
color:#fff;font-size:17px;font-weight:600;font-family:inherit;text-decoration:none;cursor:pointer}</style></head>
<body><form class="c" method="post" action="/login">%s</form></body></html>'''


def telegram_auth(token, max_age=7 * 86400):
    """Telegram imzolagan initData'dan foydalanuvchi id sini qaytaradi, aks holda None."""
    secret = hmac.new(b'WebAppData', token.encode(), hashlib.sha256).digest()

    def check(init_data):
        fields = dict(parse_qsl(init_data or '', keep_blank_values=True))
        received = fields.pop('hash', '')
        payload = '\n'.join('%s=%s' % item for item in sorted(fields.items()))
        expected = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
        if not received or not hmac.compare_digest(expected, received):
            return None
        try:
            if time.time() - int(fields.get('auth_date', '0')) > max_age:
                return None
            return int(json.loads(fields.get('user', '{}'))['id'])
        except (ValueError, KeyError, TypeError):
            return None
    return check


class BadRequest(Exception):
    pass


def coach(store, today, owner=None):
    """AI murabbiyning bugungi tanlovi va oxirgi maslahati (bot ertalab va kechqurun saqlaydi)."""
    result = {'focus': [], 'text': None}
    try:
        morning = json.loads(store.mine(owner, 'ai_morning') or '{}')
        evening = json.loads(store.mine(owner, 'ai_evening') or '{}')
    except ValueError:
        return result
    if morning.get('day') == today.isoformat():
        result['focus'], result['text'] = morning.get('focus') or [], morning.get('message') or None
    if evening.get('day') in (today.isoformat(), (today - timedelta(days=1)).isoformat()) and (
            evening['day'] == today.isoformat() or not result['text']):
        result['text'] = evening.get('advice') or result['text']
    return result


def as_json(row):
    return {'id': row['id'], 'category': row['category'], 'title': row['title'], 'day': row['day'],
            'time': row['reminder'][11:16] if row['reminder'] else None, 'done': bool(row['done']),
            'done_at': row['done_at'], 'repeat': row['repeat'], 'habit': row['source'].startswith('rep:'),
            'priority': row['priority'] or 2, 'prio_by': row['prio_by'] or 'rule'}


def parse_priority(body):
    """Ilovadan: 1/2/3 — foydalanuvchi tanladi; 'auto' yoki yo'q — AI o'zi qo'yadi."""
    value = body.get('priority')
    if value in (None, '', 'auto'):
        return None
    if value not in (1, 2, 3):
        raise BadRequest('Muhimlik noto‘g‘ri.')
    return value


def parse_task(body):
    """Ilovadan kelgan vazifani bot bilan bir xil qoidalarda tekshiradi."""
    title = str(body.get('title') or '').strip()
    if not 1 <= len(title) <= 300:
        raise BadRequest('Vazifani 1–300 belgili matn bilan yozing.')
    category = body.get('category')
    if category not in CATEGORIES:
        raise BadRequest('Bo‘limni tanlang.')
    day, reminder = body.get('day') or None, None
    repeat = body.get('repeat') or None
    if repeat is not None and not valid_repeat(repeat):
        raise BadRequest('Takrorlanish turi noto‘g‘ri.')
    if day is not None:
        try:
            day = date.fromisoformat(str(day)).isoformat()
        except ValueError:
            raise BadRequest('Sana noto‘g‘ri.') from None
    if repeat:
        # Doimiy vazifa har doim navbatdagi kunida turadi.
        today = now().date()
        base = date.fromisoformat(day) if day else today
        day = next_occurrence(repeat, base, max(base, today)).isoformat()
    clock = body.get('time') or None
    if clock is not None:
        if day is None:
            raise BadRequest('Eslatma uchun avval sanani tanlang.')
        if not re.fullmatch(r'\d{2}:\d{2}', str(clock)):
            raise BadRequest('Vaqtni HH:MM shaklida kiriting.')
        try:
            reminder = datetime.fromisoformat(day + 'T' + clock).replace(tzinfo=TZ).isoformat()
        except ValueError:
            raise BadRequest('Vaqt noto‘g‘ri.') from None
        if repeat and reminder <= now().isoformat():
            # Bugungi vaqt o'tib ketgan: keyingi navbatdan boshlanadi.
            day = next_occurrence(repeat, date.fromisoformat(day), date.fromisoformat(day) + timedelta(days=1)).isoformat()
            reminder = datetime.fromisoformat(day + 'T' + clock).replace(tzinfo=TZ).isoformat()
    return category, title, day, reminder, repeat


class Handler(BaseHTTPRequestHandler):
    store_path = None
    authenticate = None
    bot_username = None
    push_subject = None  # WEBAPP_URL: telefonga eslatma faqat HTTPS sayt bilan ishlaydi.
    notify = None  # Botdan xabar yuborish (qadam maqsadiga yetilganda).
    safety = {}
    timeout = 30  # Yarim yuborilgan so'rov oqimni abadiy band qilib turmasin.

    def log_message(self, *args):
        pass  # initData va vazifa matnlari logga tushmasin.

    def reply(self, status, payload=None, body=None, kind='application/json; charset=utf-8'):
        data = body if body is not None else json.dumps(payload, ensure_ascii=False).encode()
        tag = None
        if status == 200 and self.command == 'GET' and body is not None and urlsplit(self.path).path != '/login':
            tag = '"%s"' % hashlib.sha256(data).hexdigest()[:20]  # O'zgarmagan sahifa qayta yuklanmaydi.
            if self.headers.get('If-None-Match') == tag:
                status, data = 304, b''
        packed = len(data) > 1000 and not kind.startswith('image/') and 'gzip' in self.headers.get('Accept-Encoding', '')
        if packed:
            data = gzip.compress(data, 6)
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        if packed:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Cache-Control', 'no-cache' if tag else 'no-store')
        if tag:
            self.send_header('ETag', tag)
        for name, value in self.safety.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def read_body(self, limit):
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            length = -1
        if length < 0:
            raise BadRequest('So‘rov noto‘g‘ri.')
        if length > limit:
            raise BadRequest('So‘rov juda katta.')
        return self.rfile.read(length) if length else b''

    def cookie(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get('Cookie', ''))
        except Exception:
            return ''
        return jar[COOKIE].value if COOKIE in jar else ''

    def login_page(self, status, inner):
        self.reply(status, body=(LOGIN_PAGE % inner).encode(), kind='text/html; charset=utf-8')

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ('/', '/index.html'):
            self.reply(200, body=PAGE.read_bytes(), kind='text/html; charset=utf-8')
        elif url.path in STATIC:
            self.reply(200, body=(WEBAPP / url.path[1:]).read_bytes(), kind=STATIC[url.path])
        elif url.path == '/login':
            # Havolani ochishning o'zi kirmaydi (Telegram oldindan ko'rish uchun ochib qo'yishi mumkin), tugma bosiladi.
            code = dict(parse_qsl(url.query)).get('code', '')
            self.login_page(200, '<h1>Rejam</h1><p>Shu brauzerda vazifalaringizni ochish uchun bosing.</p>'
                            '<input type="hidden" name="code" value="%s"><button>Kirish</button>'
                            % quote(code, safe=''))
        elif self.path == '/healthz':
            # Bot 10 daqiqadan beri aylanmayotgan bo'lsa — sayt ochilsa ham xizmat sog'lom emas.
            alive = _beat is None or time.monotonic() - _beat < 600
            self.reply(200 if alive else 503, {'ok': alive})
        elif url.path == '/api/tasks':
            self.api(lambda store, owner, body: None)
        elif content.enabled() and re.fullmatch(r'/api/content/\d+', url.path):
            self.api(lambda store, owner, body: self.content_text(store, owner, int(url.path.rsplit('/', 1)[1])))
        else:
            self.reply(404, {'error': 'Topilmadi'})

    def do_POST(self):
        match = re.fullmatch(r'/api/tasks(?:/(\d+))?', urlsplit(self.path).path)
        plan = re.fullmatch(r'/api/(content|brands)(?:/(\d+))?', urlsplit(self.path).path)
        if plan and content.enabled():
            action = self.content if plan[1] == 'content' else self.brand
            return self.api(lambda store, owner, body: action(store, owner, int(plan[2]) if plan[2] else None, body), 150000)
        if self.path == '/login':
            return self.login()
        if self.path == '/api/logout':
            return self.logout()
        if self.path == '/api/push':
            return self.api(self.push)
        if self.path == '/api/quick':
            return self.api(self.quick)
        if self.path == '/api/steps' and steps.enabled():
            return self.steps()
        if not match:
            self.reply(404, {'error': 'Topilmadi'})
        elif match.group(1):
            self.api(lambda store, owner, body: self.change(store, owner, int(match.group(1)), body))
        else:
            self.api(self.create)

    def api(self, action, limit=10000):
        store = None
        try:
            body = json.loads(self.read_body(limit) or b'{}')
            if not isinstance(body, dict):
                raise BadRequest('So‘rov noto‘g‘ri.')
            store = Store(self.store_path)
            init_data = self.headers.get('X-Init-Data', '')
            if init_data:
                user = self.authenticate(init_data)
            elif self.headers.get('X-Rejam') == '1' and self.cookie():
                # Maxsus sarlavha boshqa saytlardan cookie bilan so'rov yuborishni to'sadi.
                user = store.session_owner(self.cookie())
            else:
                user = None
            owner = store.get('owner')
            if not owner:
                return self.reply(403, {'error': 'Avval botga ulaning: bot bergan havolani oching.'})
            if user is None and not init_data:
                return self.reply(401, {'error': 'Kirish uchun botdan havola oling.', 'bot': self.bot_username})
            if user is None or not store.allowed(user):
                return self.reply(403, {'error': 'Kirish faqat taklif bilan. Bot egasidan havola so‘rang.' if public()
                                        else 'Bu shaxsiy ilova. Uni bot ichidan oching.'})
            owner = int(user)  # Har kim faqat o'z vazifalarini ko'radi.
            answer = action(store, owner, body)
            if answer is not None:
                return self.reply(200, answer)
            more = dict(parse_qsl(urlsplit(self.path).query)).get('archive', '')
            archive = min(int(more), 20000) if more.isdigit() else ARCHIVE
            self.reply(200, {'today': now().date().isoformat(),
                             'push': webpush.public_key(store) if self.push_subject else None,
                             'tasks': [as_json(row) for row in store.tasks(owner, archive)],
                             'stats': insights.report(store, owner, CATEGORIES),
                             'habits': habits.report(store, owner),
                             'steps': steps.report(store, owner) if steps.enabled() else None,
                             'content': content.report(store, owner) if content.enabled() else None,
                             'ai': ai.available(), 'coach': coach(store, now().date(), owner),
                             'added': getattr(self, 'added', None), 'undo': getattr(self, 'undo', None)})
        except (BadRequest, content.Invalid) as exc:
            self.reply(400, {'error': str(exc)})
        except ValueError:
            self.reply(400, {'error': 'So‘rov noto‘g‘ri.'})
        except OSError:
            raise  # Ulanish uzilgan: javob beradigan joy yo'q.
        except Exception:
            traceback.print_exc()
            self.reply(500, {'error': 'Serverda xatolik. Birozdan keyin qayta urinib ko‘ring.'})
        finally:
            if store:
                store.db.close()

    def login(self):
        try:
            code = dict(parse_qsl(self.read_body(2000).decode('utf-8', 'replace'))).get('code', '')
        except BadRequest:
            code = ''
        store = Store(self.store_path)
        try:
            token = store.use_login(code) if code else None
        finally:
            store.db.close()
        if not token:
            return self.login_page(400, '<h1>Havola eskirgan</h1><p>Har bir havola bir marta va 10 daqiqa ishlaydi. '
                                   'Botga /sayt deb yozing — yangisini yuboradi.</p>')
        self.send_response(303)
        self.send_header('Set-Cookie', '%s=%s; Path=/; Max-Age=15552000; HttpOnly; Secure; SameSite=Lax' % (COOKIE, token))
        self.send_header('Location', '/')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def logout(self):
        if self.headers.get('X-Rejam') == '1' and self.cookie():
            store = Store(self.store_path)
            try:
                store.end_session(self.cookie())
            finally:
                store.db.close()
        self.send_response(200)
        self.send_header('Set-Cookie', '%s=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax' % COOKIE)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def push(self, store, owner, body):
        sub = body.get('subscription')
        if not self.push_subject or not webpush.AVAILABLE:
            raise BadRequest('Telefonga eslatma bu serverda yoqilmagan.')
        if not webpush.valid_subscription(sub):
            raise BadRequest('Obuna ma’lumoti noto‘g‘ri.')
        if body.get('action') == 'unsubscribe':
            store.delete_push(sub['endpoint'], owner)
            return
        store.add_push(owner, sub['endpoint'], json.dumps({'endpoint': sub['endpoint'], 'keys': sub['keys']}))
        if body.get('quiet'):
            return  # Ilova har ochilganda obunani eslatadi: sinov xabarisiz.
        # Darhol sinov xabari: foydalanuvchi eslatma qanday kelishini shu zahoti ko'radi.
        webpush.send(store, owner, {'title': 'Rejam', 'body': 'Eslatmalar yoqildi ✅ Vazifa vaqti kelganda shu yerga xabar keladi.'},
                     self.push_subject)

    def steps(self):
        """iPhone «Shortcuts» Apple Health'dagi qadamlarni yuboradi. Kirish — shaxsiy kalit bilan."""
        store = None
        try:
            raw = self.read_body(5000)
            try:
                body = json.loads(raw or b'{}')
            except ValueError:
                body = dict(parse_qsl(raw.decode('utf-8', 'replace')))
            if not isinstance(body, dict):
                raise BadRequest('So‘rov noto‘g‘ri.')
            store = Store(self.store_path)
            owner = store.get('owner')
            key = self.headers.get('X-Rejam-Key') or body.get('key')
            if not owner or not steps.check_token(store, key):
                return self.reply(403, {'error': 'Kalit noto‘g‘ri. Botga /qadam yozib, yangi kalitni oling.'})
            count = steps.parse_count(body.get('steps'))
            if count is None:
                # Shortcuts nima yuborganini ko'rish uchun (faqat qadam maydoni, kalit emas).
                print('Qadam o‘qilmadi: maydonlar=%s steps=%.120r' % (sorted(body)[:6], body.get('steps')), flush=True)
                raise BadRequest('«steps» maydonida qadam soni bo‘lishi kerak. Request Body → JSON → steps '
                                 '(Text) qiymatiga Health Samples o‘zgaruvchisini qo‘ying.')
            kcal = steps.parse_amount(body.get('calories', body.get('kcal')), 'kcal')
            km = steps.parse_amount(body.get('distance', body.get('km')), 'km')
            day = None
            if body.get('date'):
                try:
                    day = date.fromisoformat(str(body['date'])[:10])
                except ValueError:
                    raise BadRequest('Sana noto‘g‘ri (YYYY-MM-DD).') from None
            first = not store.last_steps_sync(int(owner))
            try:
                total, reached = steps.record(store, int(owner), count, day, kcal, km)
            except ValueError:
                raise BadRequest('Sana faqat so‘nggi 7 kun ichida bo‘lishi mumkin.') from None
            target = steps.goal(store)
            if self.notify and (first or reached):
                try:
                    if reached:
                        self.notify(int(owner), '🎉 %s qadam! Bugungi maqsad bajarildi 👟✅' % steps.fmt(total))
                    else:
                        self.notify(int(owner), '👟 Apple Health ulandi! Bugun: %s qadam. Endi qadamlar o‘zi kelib turadi.'
                                    % steps.fmt(total))
                except Exception:
                    pass  # Xabar ketmasa ham qadam saqlandi.
            self.reply(200, {'ok': True, 'steps': total, 'goal': target, 'reached': total >= target,
                             'calories': kcal, 'distance': km})
        except BadRequest as exc:
            self.reply(400, {'error': str(exc)})
        except ValueError:
            self.reply(400, {'error': 'So‘rov noto‘g‘ri.'})
        finally:
            if store:
                store.db.close()

    def quick(self, store, owner, body):
        text = str(body.get('text') or '').strip()
        if not 1 <= len(text) <= 300:
            raise BadRequest('Vazifani 1–300 belgili matn bilan yozing.')
        if not ai.available():
            raise BadRequest('AI ulanmagan (GEMINI_API_KEY yo‘q). Vazifani «＋» tugmasi bilan qo‘shing.')
        if not store.ai_take(owner):
            raise BadRequest(AI_SPENT % ai_limit() + ' Vazifani «＋» tugmasi bilan qo‘shing.')
        parsed = ai.parse_task(text, now())
        if not parsed:
            raise BadRequest('AI hozir javob bermadi (Google serverlari band bo‘lishi mumkin). Birozdan so‘ng qayta urinib ko‘ring yoki «＋» bilan qo‘shing.')
        category, title, day, reminder, repeat = parse_task(parsed)
        self.added = store.add(owner, category, title, day, reminder, 'ai:' + secrets.token_hex(6), repeat,
                               parsed.get('priority'), 'ai')

    def content_text(self, store, owner, item_id):
        row = content.get(store, owner, item_id)
        if not row:
            raise BadRequest('Kontent topilmadi. Ro‘yxatni yangilang.')
        return {'body': row['body']}

    def content(self, store, owner, item_id, body):
        action = body.get('action')
        if item_id is None:
            # Tarmoq xatosida qayta yuborilgan kontent ikki marta saqlanmaydi.
            self.added = content.add(store, owner, body, 'app:' + str(body.get('key') or secrets.token_hex(8))[:40])
            return
        if action == 'restore':
            content.mark_deleted(store, 'contents', owner, item_id, False)
            return
        row = content.get(store, owner, item_id)
        if not row:
            raise BadRequest('Kontent topilmadi. Ro‘yxatni yangilang.')
        if action == 'move':
            content.set_stage(store, owner, row, body.get('to'))
        elif action == 'edit':
            content.edit(store, owner, row, body)
        elif action == 'delete':
            content.mark_deleted(store, 'contents', owner, item_id, True)
        else:
            raise BadRequest('Noma’lum amal.')

    def brand(self, store, owner, brand_id, body):
        action = body.get('action')
        if brand_id is None:
            self.added = content.add_brand(store, owner, body)
            return
        if action == 'restore':
            content.mark_deleted(store, 'brands', owner, brand_id, False)
            return
        if not content.brand(store, owner, brand_id):
            raise BadRequest('Bo‘lim topilmadi. Sahifani yangilang.')
        if action == 'edit':
            content.edit_brand(store, owner, brand_id, body)
        elif action == 'delete':
            content.mark_deleted(store, 'brands', owner, brand_id, True)
        else:
            raise BadRequest('Noma’lum amal.')

    def create(self, store, owner, body):
        category, title, day, reminder, repeat = parse_task(body)
        if reminder and reminder <= now().isoformat():
            raise BadRequest('Eslatma vaqti o‘tib ketgan. Kelajakdagi vaqtni tanlang.')
        # Tarmoq xatosida qayta yuborilgan vazifa ikki marta saqlanmaydi.
        source = 'app:%d:%s' % (owner, str(body.get('key') or secrets.token_hex(8))[:40])
        store.add(owner, category, title, day, reminder, source, repeat, parse_priority(body), 'user')

    def change(self, store, owner, task_id, body):
        action = body.get('action')
        if action == 'restore':
            if not store.restore(owner, task_id):
                raise BadRequest('Bu vazifani qaytarib bo‘lmadi.')
            return
        row = store.task(owner, task_id)
        if not row:
            raise BadRequest('Vazifa topilmadi. Ro‘yxatni yangilang.')
        if action in ('done', 'undo'):
            if action == 'done' and row['repeat'] and row['day'] and row['day'] > now().date().isoformat():
                raise BadRequest('Bu doimiy ish navbatdagi kunida (%s) bajariladi.' % row['day'])
            store.complete(owner, task_id, action == 'done')
            if action == 'done':
                # «Qaytarish» uchun: doimiy ishda arxivga tushgan nusxa, oddiy ishda vazifaning o'zi.
                self.undo = store.habit_log(owner, task_id).get(row['day']) if row['repeat'] else task_id
        elif action == 'tomorrow':
            store.tomorrow(owner, task_id, (now().date() + timedelta(days=1)).isoformat())
        elif action == 'delete':
            self.undo = store.delete(owner, task_id)
        elif action == 'split':
            if not ai.available():
                raise BadRequest('AI ulanmagan.')
            if store.has_steps(owner, task_id):
                raise BadRequest('Bu ish allaqachon qadamlarga bo‘lingan. Avval o‘shalarni tugating.')
            if not store.ai_take(owner):
                raise BadRequest(AI_SPENT % ai_limit())
            steps = ai.split_task(row['title'])
            if not steps:
                raise BadRequest('AI hozir javob bermadi. Keyinroq urinib ko‘ring.')
            store.add_steps(owner, row, steps)
        elif action == 'edit':
            category, title, day, reminder, repeat = parse_task(body)
            if (body.get('day'), body.get('time') or None, repeat) == (
                    row['day'], row['reminder'][11:16] if row['reminder'] else None, row['repeat']):
                # Faqat nomi yoki bo'limi o'zgardi: bugungi navbat (vaqti o'tgan bo'lsa ham) joyida qoladi.
                day, reminder = row['day'], row['reminder']
            if reminder and reminder != row['reminder'] and reminder <= now().isoformat():
                raise BadRequest('Eslatma vaqti o‘tib ketgan. Kelajakdagi vaqtni tanlang.')
            prio = parse_priority(body)
            store.edit(owner, task_id, category, title, day, reminder, repeat)
            if prio:
                store.set_priority(owner, task_id, prio, 'user')
            elif 'priority' in body and row['prio_by'] == 'user':
                store.set_priority(owner, task_id, None, 'rule')  # «Avto»ga qaytarildi — AI qayta baholaydi.
        elif action == 'priority':
            prio = parse_priority(body)
            store.set_priority(owner, task_id, prio, 'user') if prio else store.set_priority(owner, task_id, None, 'rule')
        else:
            raise BadRequest('Noma’lum amal.')


def serve(store_path, authenticate, host, port, bot_username=None, push_subject=None, notify=None):
    handler = type('RejamHandler', (Handler,), {'store_path': str(store_path), 'bot_username': bot_username,
                                                'push_subject': push_subject, 'safety': security_headers(),
                                                'notify': staticmethod(notify) if notify else None,
                                                'authenticate': staticmethod(authenticate)})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
