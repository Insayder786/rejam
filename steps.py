"""Kunlik qadamlar: iPhone «Shortcuts» Apple Health'dan qadam sonini /api/steps ga yuboradi.

Maqsadga (standart 15 000) yetilganda «👟 Qadamlar» doimiy ishi o'zi bajarilgan bo'ladi —
seriya, foiz va o'sish grafigi boshqa doimiy ishlar bilan bir xil hisoblanadi.
"""
import hmac
import os
import re
import secrets
from datetime import timedelta

from storage import now

DEFAULT_GOAL = 15000
KCAL_PER_STEP = 0.04   # Health kaloriya yubormasa — taxminiy faol kaloriya (≈70 kg odam, yurish)
KM_PER_STEP = 0.00075  # o'rtacha qadam uzunligi ≈ 75 sm
MONTHS = ('yan', 'fev', 'mar', 'apr', 'may', 'iyn', 'iyl', 'avg', 'sen', 'okt', 'noy', 'dek')


def enabled():
    """Qadamlar bo'limi yoqilganmi. Sherik nusxasida o'chiq: .env da REJAM_STEPS=0."""
    return os.environ.get('REJAM_STEPS', '1').strip() != '0'


def fmt(n):
    return '{:,}'.format(int(n)).replace(',', ' ')


def goal(store):
    return int(store.get('steps_goal') or DEFAULT_GOAL)


def kcal_goal(store):
    return int(store.get('kcal_goal') or round(goal(store) * KCAL_PER_STEP, -1))


def km_goal(store):
    return round(goal(store) * KM_PER_STEP, 1)


def title(target):
    return '👟 %s qadam' % fmt(target)


def token(store, renew=False):
    """Shortcuts uchun shaxsiy kalit. Yangilansa, eski kalit bilan yuborilgan qadamlar qabul qilinmaydi."""
    if renew or not store.get('steps_token'):
        store.set('steps_token', secrets.token_urlsafe(24))
    return store.get('steps_token')


def check_token(store, value):
    saved = store.get('steps_token')
    return bool(saved and value and hmac.compare_digest(saved.encode(), str(value).encode()))


def habit_id(store, owner):
    """«👟 Qadamlar» doimiy ishi; o'chirib yuborilgan bo'lsa — None."""
    value = store.get('steps_task')
    if not value:
        return None
    row = store.task(owner, int(value))
    return row['id'] if row and row['repeat'] and not row['done'] else None


def enable(store, owner, target=None):
    """Qadamlarni yoqadi: kalit va «👟 15 000 qadam» doimiy ishi (bo'lmasa) yaratiladi."""
    if target:
        store.set('steps_goal', target)
    target = goal(store)
    token(store)
    task_id = habit_id(store, owner)
    if task_id:
        row = store.task(owner, task_id)
        store.edit(owner, task_id, row['category'], title(target), row['day'], row['reminder'], row['repeat'])
    else:
        task_id = store.add(owner, 'personal', title(target), now().date().isoformat(), None,
                            'steps:' + secrets.token_hex(4), 'daily')
        store.set('steps_task', task_id)
    return task_id


def _one(text):
    text = re.sub(r'[.,]\d{1,2}(?=\D*$)', '', text.strip())  # kasr qismi («12345.6 count»)
    digits = re.sub(r'\D', '', text)
    if not digits or len(digits) > 7:
        return None
    return int(digits)


def parse_count(value):
    """Shortcuts sonni «12 345», «12,345», «12345.0 count», ro'yxat yoki bo'sh (hali qadam yo'q) yuborishi mumkin."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = int(value)
    elif isinstance(value, list):
        parts = [parse_count(v) for v in value]
        parts = [p for p in parts if p is not None]
        number = max(parts) if parts else (0 if not value else None)
    elif value is None:
        return None
    else:
        lines = [line for line in str(value).splitlines() if line.strip()]
        if not lines:
            return 0  # Yarim tundan keyin hali qadam yo'q — Health bo'sh qaytaradi.
        parts = [_one(line) for line in lines]
        if None in parts:
            return None
        number = max(parts)
    return number if 0 <= number <= 300000 else None


def _number(text):
    """«423,5 kcal», «8.31 km», «1 234,5» → float."""
    text = re.sub(r'[\s\u00a0\u202f]', '', text)
    match = re.search(r'\d[\d.,]*', text)
    if not match:
        return None
    raw = match.group(0).rstrip('.,')
    if ',' in raw and '.' in raw:  # birinchisi — minglik ajratgich
        sep = ',' if raw.index(',') < raw.index('.') else '.'
        raw = raw.replace(sep, '').replace(',', '.')
    elif raw.count(',') == 1 and len(raw.split(',')[1]) != 3:
        raw = raw.replace(',', '.')
    elif raw.count(',') or raw.count('.') > 1:
        raw = raw.replace(',', '').replace('.', '')
    try:
        return float(raw)
    except ValueError:
        return None


def parse_amount(value, kind):
    """Kaloriya (kind='kcal') yoki masofa (kind='km'). Maydon yo'q — None, bo'sh — 0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        items = value if isinstance(value, list) else [l for l in str(value).splitlines() if l.strip()]
        if not items:
            return 0.0
        numbers = []
        for item in items:
            text = str(item)
            number = _number(text)
            if number is None:
                return None
            low = text.lower()
            if kind == 'kcal' and re.search(r'\bk?j\b', low):
                number /= 4.184 if 'kj' in low else 4184
            if kind == 'km':
                if re.search(r'\bmi\b|mile', low):
                    number *= 1.609344
                elif re.search(r'(^|[\d\s])m\b', low):
                    number /= 1000
            numbers.append(number)
        number = max(numbers)
    limit = 20000 if kind == 'kcal' else 300
    return round(number, 2 if kind == 'km' else 1) if 0 <= number <= limit else None


def record(store, owner, count, day=None, kcal=None, km=None):
    """Qadamni (va bo'lsa kaloriya, masofani) saqlaydi. Natija: (kunlik qadam, shu safar maqsadga yetildimi)."""
    today = now().date()
    day = day or today
    if day > today or day < today - timedelta(days=7):
        raise ValueError('sana')
    total = store.save_steps(owner, day.isoformat(), count, kcal, km)
    reached = False
    target = goal(store)
    if total >= target:
        task_id = habit_id(store, owner)
        if task_id:
            reached = store.complete_on(owner, task_id, day.isoformat())
        elif not store.db.execute("SELECT 1 FROM tasks WHERE owner=? AND source LIKE 'rep:%' AND day=? AND title=?",
                                  (owner, day.isoformat(), title(target))).fetchone():
            # «👟 Qadamlar» doimiy ishi o'chirilgan bo'lsa ham, maqsad kuni bajarilgan ishlarga qo'shiladi.
            reached = store.add_done(owner, 'personal', title(target), day.isoformat(),
                                     'steps-done:%s' % day.isoformat())
    return total, reached


def _activity(count, kcal, km):
    """Health yubormagan qiymat qadamdan taxminlanadi; est — taxminiy ekanini bildiradi."""
    if count is None:
        return {'count': None, 'kcal': None, 'km': None, 'kcal_est': False, 'km_est': False}
    return {'count': count,
            'kcal': round(kcal) if kcal is not None else round(count * KCAL_PER_STEP),
            'km': round(km, 1) if km is not None else round(count * KM_PER_STEP, 1),
            'kcal_est': kcal is None, 'km_est': km is None}


def report(store, owner, today=None):
    """Ilova uchun: bugun (qadam, kaloriya, km), maqsadlar, so'nggi 14 kun, o'rtacha va eng yaxshi kun."""
    if not store.get('steps_token'):
        return None
    today = today or now().date()
    target = goal(store)
    rows = store.activity_since(owner, (today - timedelta(days=29)).isoformat())
    counts = {d: r[0] for d, r in rows.items()}
    days = []
    for i in range(14):
        day = today - timedelta(days=13 - i)
        item = {'day': day.isoformat(), 'label': '%d' % day.day}
        item.update(_activity(*rows.get(day.isoformat(), (None, None, None))))
        days.append(item)
    past = [c for d, c in counts.items() if d < today.isoformat()]
    week = [counts[d] for d in counts if (today - timedelta(days=7)).isoformat() <= d < today.isoformat()]
    best_day = max(counts.items(), key=lambda kv: kv[1]) if counts else None
    now_ = days[-1]
    return {
        'goal': target, 'kcal_goal': kcal_goal(store), 'km_goal': km_goal(store),
        'today': now_['count'], 'kcal': now_['kcal'], 'km': now_['km'],
        'kcal_est': now_['kcal_est'], 'km_est': now_['km_est'], 'days': days,
        'avg7': round(sum(week) / len(week)) if week else None,
        'reached30': sum(1 for c in past if c >= target), 'tracked30': len(past),
        'best': {'day': best_day[0], 'count': best_day[1]} if best_day else None,
        'synced': store.last_steps_sync(owner), 'habit': habit_id(store, owner),
    }


def bar(count, target, width=10):
    filled = min(width, round(width * count / target)) if target else 0
    return '▓' * filled + '░' * (width - filled)


def text(store, owner, base_url, guide=None):
    """Botdagi /qadam xabari: bugungi holat va Shortcuts sozlash yo'riqnomasi."""
    data = report(store, owner)
    target = data['goal']
    lines = ['👟 Qadamlar · maqsad %s' % fmt(target)]
    if data['today'] is not None:
        pct = round(100 * data['today'] / target)
        lines.append('\nBugun: %s qadam (%d%%)\n%s' % (fmt(data['today']), pct, bar(data['today'], target)))
        lines.append('🔥 %s%s kkal · 📍 %s%s km' % ('≈' if data['kcal_est'] else '', fmt(data['kcal']),
                                                  '≈' if data['km_est'] else '', data['km']))
        if data['today'] >= target:
            lines.append('🎉 Maqsadga yetdingiz!')
        else:
            lines.append('Yana %s qadam qoldi' % fmt(target - data['today']))
    else:
        lines.append('\nBugun hali qadam kelmagan.')
    if data['avg7'] is not None:
        lines.append('\nO‘rtacha (7 kun): %s · 30 kunda maqsadga %d marta yetildi'
                     % (fmt(data['avg7']), data['reached30']))
    if guide or (guide is None and not data['synced']):
        lines.append('\n⚙️ iPhone’da bir marta sozlash (5 daqiqa):\n'
                     '1. Shortcuts → pastda Shortcuts bo‘limi → «+» → yangi shortcut nomini «Rejam qadam» qo‘ying '
                     '(avtomatizatsiyalar shu nom bilan ishga tushiradi).\n'
                     '2. Find Health Samples: Type — Steps, Start Date — is today, Group By — Day, Unit — count.\n'
                     '3. (Kaloriya uchun) yana Find Health Samples: Type — Active Energy, Start Date — is today, '
                     'Group By — Day, Unit — kcal.\n'
                     '4. (Masofa uchun) yana Find Health Samples: Type — Walking + Running Distance, '
                     'Start Date — is today, Group By — Day, Unit — km.\n'
                     '5. Get Contents of URL:\n'
                     '   URL: %s/api/steps\n'
                     '   Method: POST · Request Body: JSON\n'
                     '   steps (Text) → 2-qadamdagi Health Samples\n'
                     '   calories (Text) → 3-qadamdagi Health Samples\n'
                     '   distance (Text) → 4-qadamdagi Health Samples\n'
                     '   Headers: X-Rejam-Key → pastdagi kalit\n'
                     '6. Done. ▶️ bilan sinab ko‘ring — botga «👟 Apple Health ulandi» keladi.\n'
                     '7. O‘zi yuborib tursin: Automation → «+» → Time of Day → 23:50, Daily, Run Immediately → Next → '
                     'Run Shortcut → «Rejam qadam». Kun davomida yangilanib tursin desangiz, har soat uchun ham qo‘shing.\n'
                     '3–4-qadamlar ixtiyoriy: bo‘lmasa kaloriya va masofa qadamdan taxminan hisoblanadi (≈).\n'
                     '\n🔑 Kalit (hech kimga bermang):' % base_url)
    return '\n'.join(lines)
