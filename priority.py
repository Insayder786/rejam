"""Vazifaning muhimligi: 1 — yuqori, 2 — o'rta, 3 — past.

Eisenhower qoidasi asosida: sog'liq, pul/qonuniy majburiyatlar, boshqalar kutayotgan muddatli ishlar — yuqori;
odatiy ish, o'qish, sport — o'rta; dam olish va «bo'lsa yaxshi» ishlar — past.

Vazifa qo'shilganda darhol shu kalit so'zlar bo'yicha baho qo'yiladi (prio_by='rule'), keyin AI ulangan bo'lsa
fon jarayoni uni aniqlashtiradi (prio_by='ai'). Foydalanuvchi o'zi tanlasa (prio_by='user') — AI tegmaydi.
"""
import logging
import re
import threading
import time

LEVELS = {1: '🔴 Yuqori', 2: '🟠 O‘rta', 3: '⚪ Past'}
MARKS = {1: '🔴', 2: '🟠', 3: '⚪'}
log = logging.getLogger('rejam.priority')

HIGH = (
    # sog'liq
    'shifokor', 'doktor', 'vrach', 'врач', 'kasalxona', 'poliklinika', 'shifoxona', 'klinika', 'dori', 'tabletka',
    'tahlil', 'analiz', 'анализ', 'stomatolog', 'operatsiya', 'emlash', 'ukol', 'укол', 'tibbiy', 'bosim',
    'harorat', 'davolan', 'doctor', 'medicine', 'hospital',
    # pul va hujjatlar
    "to'lov", 'tolov', 'to‘lov', 'оплат', 'soliq', 'налог', 'kredit', 'кредит', 'qarz', 'долг', 'ijara', 'аренд',
    'kommunal', 'jarima', 'штраф', 'pasport', 'viza', 'hujjat', 'notarius', 'sud', 'shartnoma', 'договор',
    'payment', 'invoice', 'hisob-faktura',
    # muddat va boshqalar kutayotgan ishlar
    'dedlayn', 'deadline', 'дедлайн', 'muddat', 'topshir', 'imtihon', 'экзамен', 'exam', 'mijoz', 'клиент',
    'client', 'rahbar', 'direktor', 'boss', 'majlis', 'uchrashuv', 'встреча', 'meeting', 'intervyu',
    # shoshilinch
    'shoshilinch', 'zudlik', 'srochno', 'срочно', 'urgent', 'asap', 'muhim', 'важно', 'important',
)
LOW = (
    'film', 'kino', 'serial', 'сериал', "o'yin", 'o‘yin', 'oyin', 'игра', 'game', 'dam ol', 'sayr', 'прогулк',
    'youtube', 'instagram', 'tiktok', 'qachondir', 'balki', 'ixtiyoriy', 'xohlasam', 'vaqt bo‘lsa', "vaqt bo'lsa",
    'когда-нибудь', 'maybe', 'someday',
)


def normalize(text):
    return re.sub(r"[ʻʼ’`‘]", "'", text.lower())


def pattern(words):
    # So'z boshidan qidiriladi: «dori» → «dorini», lekin «o'tish» ichidagi bo'lak hisoblanmaydi.
    return re.compile(r"(?<![\w'])(?:%s)" % '|'.join(re.escape(normalize(w)) for w in words))


HIGH_RE, LOW_RE = pattern(HIGH), pattern(LOW)


def guess(title, category=None):
    """AI'siz tezkor baho: kalit so'zlar bo'yicha."""
    text = normalize(title)
    if HIGH_RE.search(text):
        return 1
    if LOW_RE.search(text):
        return 3
    return 2


def label(priority):
    return LEVELS.get(priority or 2)


def rate_pending(store, ai_module, limit=25):
    """AI hali ko'rmagan ochiq ishlarni bitta so'rovda baholaydi. Nechta yangilanganini qaytaradi; xato bo'lsa None."""
    total = 0
    for owner in store.people():  # Har kimning ishlari alohida so'rovda: birovning matni boshqasinikiga aralashmaydi.
        rows = store.unrated(limit, owner)
        if not rows or not store.ai_take(owner):
            continue
        result = ai_module.rate_priorities(rows)
        if result is None:
            return None
        for row in rows:
            store.set_priority(row['owner'], row['id'], result.get(row['id'], row['priority'] or 2), 'ai', only_from='rule')
        total += len(rows)
    return total


def worker(store_path, ai_module, idle=20, backoff=300):
    """Fon jarayoni: yangi ishlar paydo bo'lsa AI bilan baholaydi. Botni hech qachon to'xtatmaydi."""
    from storage import Store

    def loop():
        store = Store(store_path)
        while True:
            wait = idle
            try:
                if ai_module.available():
                    if rate_pending(store, ai_module) is None:
                        wait = backoff  # Google band — biroz kutamiz, qoidaga ko'ra baho baribir turibdi.
                else:
                    wait = backoff
            except Exception:
                log.exception('Muhimlikni baholashda xato')
                wait = backoff
            time.sleep(wait)

    thread = threading.Thread(target=loop, daemon=True, name='priority')
    thread.start()
    return thread
