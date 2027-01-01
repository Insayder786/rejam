#!/usr/bin/env python3
"""Python 3.9+, tashqi paketlar talab qilinmaydi."""
import fcntl
import getpass
import json
import os
from pathlib import Path
import queue
import re
import secrets
import sqlite3
import sys
import threading
import time
import traceback

import ai
import backup
from bot import Bot, commands
import priority
from storage import Store, now, public
from telegram_api import APIError, Telegram
import web
import webpush

ROOT = Path(__file__).resolve().parent


def load_env():
    # Hostingda sozlamalar panelning Environment bo'limida yoki .env faylida turadi.
    env = ROOT / '.env'
    if env.exists():
        for line in env.read_text().splitlines():
            key, sep, value = line.partition('=')
            if sep and key.strip() and not key.startswith('#'):
                os.environ.setdefault(key.strip(), value.strip())


def handle(bot, store, update):
    """Bitta xabardagi kutilmagan xato botni to'xtatmaydi, foydalanuvchi esa javobsiz qolmaydi."""
    try:
        bot.handle(update)
    except APIError:
        raise
    except Exception:
        traceback.print_exc()
        who = ((update.get('callback_query') or update.get('message') or {}).get('from') or {}).get('id')
        if store.allowed(who):
            bot.send(who, '⚠️ Kutilmagan xatolik yuz berdi. Qayta urinib ko‘ring yoki /start ni bosing.')


CREW = 4


def crew(make_bot):
    """Ommaviy rejim: bir odamning sekin so'rovi (AI, ovoz) yoki xatosi boshqalarni kutdirmaydi.

    Har bir odam doim bitta oqimga tushadi, shuning uchun uning xabarlari tartibi buzilmaydi. Eslatmalar alohida
    oqimlarda. SQLite ulanishi oqimga bog'langani uchun har oqimning o'z Bot va Store'i bor.
    """
    boxes = [queue.Queue() for _ in range(CREW)]

    def answer(box):
        bot = make_bot()
        while True:
            update = box.get()
            try:
                handle(bot, bot.store, update)
            except APIError as exc:
                print('Javob yuborilmadi (%s).' % exc.code, flush=True)
            except Exception:
                traceback.print_exc()

    def remind(number):
        bot = make_bot()
        while True:
            try:
                people = [p for p in bot.store.people() if p % CREW == number]
            except sqlite3.Error:
                traceback.print_exc()
                people = []
            for person in people:
                try:
                    bot.remind_person(person)
                except APIError as exc:
                    print('Eslatma kechikdi (%s).' % exc.code, flush=True)
                    if exc.code == 429:
                        time.sleep(exc.retry_after)
                except Exception:
                    traceback.print_exc()
            time.sleep(5)

    for number, box in enumerate(boxes):
        threading.Thread(target=answer, args=(box,), daemon=True).start()
        threading.Thread(target=remind, args=(number,), daemon=True).start()

    def give(update):
        sender = (update.get('callback_query') or update.get('message') or {}).get('from') or {}
        boxes[sender.get('id', 0) % CREW].put(update)
    return give


def main():
    os.umask(0o077)
    load_env()
    data = ROOT / 'data'
    data.mkdir(mode=0o700, exist_ok=True)
    lock = (data / 'bot.lock').open('w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('Bot boshqa oynada ishlayapti. O‘sha oynadan foydalaning.')
        return
    config = data / 'config.json'
    token = (os.environ.get('TELEGRAM_BOT_TOKEN') or os.environ.get('BOT_TOKEN') or '').strip()
    if not token and config.exists():
        try:
            token = json.loads(config.read_text())['token']
        except (ValueError, KeyError):
            print('Sozlama fayli o‘qilmadi. data/config.json faylini tekshiring.')
            return
    fresh = not token
    if fresh and not sys.stdin.isatty():
        print('Token topilmadi. BOT_TOKEN muhit o‘zgaruvchisini qo‘ying.')
        return
    if fresh:
        print('REJAM — shaxsiy vazifalar boti\n')
        print('1. Telegramda @BotFather ni oching.\n2. /newbot orqali bot yarating.\n'
              '3. Berilgan tokenni pastga kiriting. Yozuv ekranda ko‘rinmaydi.\n')
        token = getpass.getpass('Bot tokeni: ').strip()
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+', token):
        print('Token shakli noto‘g‘ri. @BotFather bergan tokenni to‘liq kiriting.')
        return
    api = Telegram(token)
    while True:
        try:
            me = api.call('getMe')
            webhook = api.call('getWebhookInfo')
            break
        except APIError as exc:
            print('Ulanish amalga oshmadi (%s). Token va internetni tekshiring.' % exc.code, flush=True)
            if fresh or not exc.temporary:
                return
            time.sleep(10)  # Server internetdan oldin yonishi mumkin: kutib, qayta uriniladi.
    if webhook.get('url'):
        print('Bu bot boshqa xizmatga webhook orqali ulangan. Rejam uchun yangi bot tokenidan foydalaning.')
        return
    if fresh:
        config.write_text(json.dumps({'token': token}))
        config.chmod(0o600)
    store = Store(data / 'rejam.sqlite3')
    if not store.get('owner') and os.environ.get('OWNER_ID', '').strip().isdigit():
        store.set('owner', os.environ['OWNER_ID'].strip())
    if not store.get('owner'):
        code = store.get('pair_code') or secrets.token_urlsafe(18)
        store.set('pair_code', code)
        print('\nFaqat o‘zingiz ushbu havolani ochib START bosing:\n')
        print('https://t.me/%s?start=%s\n' % (me['username'], code))
    print('@%s ishlayapti. Bu oynani ochiq qoldiring. To‘xtatish: Ctrl+C.' % me['username'])
    print('Kompyuter uxlaganda yoki o‘chirilganda bot va eslatmalar to‘xtaydi.\n')
    port = os.environ.get('SERVER_PORT') or os.environ.get('PORT')
    host = '0.0.0.0' if port else '127.0.0.1'
    webapp_url = os.environ.get('WEBAPP_URL', '').strip().rstrip('/') or None
    if webapp_url and not webapp_url.startswith('https://'):
        print('WEBAPP_URL https:// bilan boshlanishi kerak. Ilova tugmasi qo‘shilmadi.')
        webapp_url = None
    try:
        api.call('setChatMenuButton', menu_button={'type': 'web_app', 'text': 'Rejam',
                 'web_app': {'url': webapp_url}} if webapp_url else {'type': 'commands'})
    except APIError as exc:
        print('Menyu tugmasi o‘rnatilmadi (%s).' % exc.code)
    try:
        api.call('setMyCommands', commands=commands())
    except APIError as exc:
        print('Buyruqlar ro‘yxati o‘rnatilmadi (%s).' % exc.code)
    print('Ilova: %s' % (webapp_url or 'faqat lokal, http://127.0.0.1:%s' % (port or 8787)))
    notify = lambda owner, text: api.call('sendMessage', chat_id=owner, text=text)
    web.serve(data / 'rejam.sqlite3', web.telegram_auth(token), host, int(port or 8787), me['username'], webapp_url, notify)
    if webapp_url and not webpush.AVAILABLE:
        print('cryptography o‘rnatilmagan: telefonga eslatma o‘chiq, Telegram eslatmasi ishlaydi.')

    def make_bot(base=None):
        base = base or Store(data / 'rejam.sqlite3')
        push = (lambda owner, message: webpush.send(base, owner, message, webapp_url)) if webapp_url and webpush.AVAILABLE else None
        return Bot(api, base, webapp_url, push, me['username'])

    bot = make_bot(store)
    give = crew(make_bot) if public() else None
    # Yangi vazifalarga AI fon rejimida muhimlik qo'yadi (AI kaliti bo'lmasa — kalit so'zlar bo'yicha qoladi).
    priority.worker(data / 'rejam.sqlite3', ai)
    offset = int(store.get('offset', '0'))
    conflicts, backed = 0, None
    while True:
        web.beat()
        try:
            updates = api.call('getUpdates', offset=offset, timeout=5,
                               allowed_updates=['message', 'callback_query'])
            for update in updates:
                # Qabul qilingan buyruqni tarmoq xatosida qayta bajarib yubormang.
                offset = update['update_id'] + 1
                store.set('offset', offset)
                give(update) if give else handle(bot, store, update)
            conflicts = 0
            if not give:
                bot.remind()
            if backed != now().date():
                backed = now().date()
                try:
                    backup.daily(store, data / 'auto-backup', backed.isoformat())
                except (OSError, sqlite3.Error) as exc:  # Zaxira olinmasa ham eslatmalar ishlayveradi.
                    print('Zaxira nusxa olinmadi: %s' % exc, flush=True)
        except APIError as exc:
            # 409: qayta ishga tushganda eski nusxa bir necha soniya band qilib turishi mumkin — darrov taslim bo'lmaymiz.
            conflicts += exc.code == 409
            if exc.code == 401 or conflicts > 20:
                print('Bot to‘xtadi (%s). Token bekor qilingan yoki bot boshqa joyda ishlayapti.' % exc.code)
                break
            print('Telegram bilan aloqa uzildi (%s). Qayta ulanmoqda…' % exc.code)
            time.sleep(exc.retry_after)
        except Exception:
            # Bitta g'alati xabar butun botni to'xtatib qo'ymasin.
            traceback.print_exc()
            time.sleep(10)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nBot to‘xtatildi. Vazifalar saqlangan.')
