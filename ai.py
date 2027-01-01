"""Sun'iy intellekt yordamchisi (Google Gemini): oddiy gapdan vazifa, kunning muhim ishlari, kechki maslahat,
ishni qadamlarga bo'lish.

GEMINI_API_KEY bo'lmasa yoki AI javob bermasa, bot odatdagidek ishlayveradi — har bir chaqiruv None qaytaradi.
"""
import base64
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

from storage import valid_repeat

API_URL = 'https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent'
# Asosiy model band yoki ishlamasa (limit, server xatosi), yengilrog'iga o'tiladi.
MODELS = (os.environ.get('GEMINI_MODEL') or 'gemini-3.6-flash', 'gemini-3.5-flash-lite')
WEEKDAYS = ('dushanba', 'seshanba', 'chorshanba', 'payshanba', 'juma', 'shanba', 'yakshanba')
CATEGORY_HINT = ('work — ish, ofis, mijoz, hisobot; career — o‘qish, kurs, malaka, rezyume, til o‘rganish; '
                 'family — oila, ota-ona, bolalar, uy ishlari; personal — sport, sog‘liq, kitob, dam olish, shaxsiy ishlar')
PRIORITY_HINT = ('Muhimlik (Eisenhower qoidasi, oqibatiga qarab): high — sog‘liq va xavfsizlik (shifokor, dori, tahlil), '
                 'pul va hujjat majburiyatlari (to‘lov, soliq, kredit, qarz, shartnoma), boshqalar kutayotgan yoki muddati '
                 'aniq ishlar (mijoz, rahbar, topshiriq, imtihon), oila uchun jiddiy ishlar; medium — odatiy ish, o‘qish, '
                 'malaka oshirish, sport, uy ishlari, qarindoshlarga qo‘ng‘iroq; low — dam olish, ko‘ngilochar va '
                 '«bo‘lsa yaxshi» ishlar. Ko‘pchilik ishlar medium; high faqat haqiqatan muhimlariga.')
PRIORITY_CODES = {'high': 1, 'medium': 2, 'low': 3}
RETRY_WAIT = 2
# Foydalanuvchi javob kutib turganda (tez) va fon ishlarida: bitta urinish va jami vaqt chegarasi, soniya.
FAST, SLOW = (12, 30), (60, 150)
SLOW_MEMORY = 900  # Javob bermagan model shuncha vaqt navbat oxirida turadi.
_slow = {}
log = logging.getLogger('rejam.ai')


def available():
    return bool(os.environ.get('GEMINI_API_KEY'))


def post(model, body, timeout=60):
    request = urllib.request.Request(API_URL % model, data=json.dumps(body).encode(), method='POST', headers={
        'Content-Type': 'application/json',
        'x-goog-api-key': os.environ['GEMINI_API_KEY']})  # Kalit URL'da emas, sarlavhada — loglarga tushmasin.
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def ask(system, prompt, schema, thinking=None, limits=SLOW, audio=None):
    """Bitta so'rov, javob JSON sxemaga mos keladi. Xato bo'lsa — None. `audio` — (baytlar, mime)."""
    if not available():
        return None
    config = {'response_mime_type': 'application/json', 'response_schema': schema}
    if thinking:
        config['thinking_config'] = {'thinking_level': thinking}
    body = {'system_instruction': {'parts': [{'text': system}]},
            'contents': [{'role': 'user', 'parts': [{'text': prompt}]}], 'generationConfig': config}
    if audio:
        body['contents'][0]['parts'].append({'inline_data': {'mime_type': audio[1], 'data': base64.b64encode(audio[0]).decode()}})
    single, total = limits
    started = time.monotonic()
    left = lambda: total - (time.monotonic() - started)
    # Google "band" (429/503) desa: ikkala model bilan yana urinamiz, oraliqda biroz kutib — odatda bir-ikki soniyada o'tadi.
    models = sorted(MODELS, key=lambda m: _slow.get(m, 0) > time.monotonic())
    attempts = [(model, 0) for model in models] + [(model, RETRY_WAIT) for model in models]
    for model, wait in attempts:
        if left() < 3:
            break
        if wait:
            time.sleep(wait)
        try:
            payload = post(model, body, min(single, left()))
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode('utf-8', 'replace')
            if exc.code == 400 and 'thinking' in detail.lower() and 'thinking_config' in config:
                # Model bu o'ylash darajasini qo'llamasa — standart sozlama bilan qayta.
                del config['thinking_config']
                try:
                    payload = post(model, body, max(3, min(single, left())))
                except (urllib.error.URLError, TimeoutError, ValueError):
                    continue
            else:
                log.warning('AI: %s xatosi %s: %s', model, exc.code, detail)
                if exc.code == 429 or exc.code >= 500:
                    continue
                return None
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            log.warning('AI: %s ulanmadi: %s', model, exc)
            _slow[model] = time.monotonic() + SLOW_MEMORY
            continue
        try:
            text = ''.join(part.get('text', '') for part in payload['candidates'][0]['content']['parts']
                           if not part.get('thought'))
            return json.loads(text)
        except (KeyError, IndexError, TypeError, ValueError):
            log.warning('AI: %s javobini o‘qib bo‘lmadi', model)  # Matni yozilmaydi: ichida odamlarning ishlari bor.
            return None
    return None


def calendar(today):
    """Model «ertaga», «juma kuni» kabi so'zlarni to'g'ri sanaga aylantirishi uchun yaqin 8 kun."""
    return '\n'.join('%s — %s%s' % ((today + timedelta(days=i)).isoformat(), WEEKDAYS[(today + timedelta(days=i)).weekday()],
                                     {0: ' (bugun)', 1: ' (ertaga)'}.get(i, '')) for i in range(8))


TASK_SCHEMA = {
    'type': 'OBJECT',
    'properties': {
        'category': {'type': 'STRING', 'enum': ['work', 'career', 'family', 'personal']},
        'title': {'type': 'STRING'},
        'day': {'type': 'STRING', 'description': 'YYYY-MM-DD yoki bo‘sh satr'},
        'time': {'type': 'STRING', 'description': 'HH:MM yoki bo‘sh satr'},
        'repeat': {'type': 'STRING', 'description': 'daily, weekdays, weekly, alt, w:<raqamlar>, m:<sana> yoki bo‘sh satr'},
        'priority': {'type': 'STRING', 'enum': ['high', 'medium', 'low']},
    },
    'required': ['category', 'title', 'day', 'time', 'repeat', 'priority'],
}


RULES = ('Gap o‘zbek, rus yoki ingliz tilida bo‘lishi mumkin.\n'
              'Bo‘limlar: ' + CATEGORY_HINT + '.\n'
              'title — qisqa, aniq vazifa nomi o‘zbek tilida, katta harf bilan boshlanadi; sana va vaqt so‘zlarini '
              'unga qo‘shma. Foydalanuvchi boshqa tilda yozgan bo‘lsa ham nomni o‘zbekchaga o‘gir.\n'
              'day — sana aytilgan bo‘lsa YYYY-MM-DD; «bugun» degan yoki faqat vaqt aytilgan bo‘lsa bugungi sana; '
              'umuman sana aytilmagan bo‘lsa bo‘sh satr.\n'
              'time — soat aytilgan bo‘lsa HH:MM (24 soatlik; «kechqurun 7» = 19:00, «ertalab» aniq soatsiz bo‘lsa bo‘sh); '
              'aks holda bo‘sh satr.\n'
              'repeat — «har kuni» = daily, «ish kunlari»/«dushanbadan jumagacha» = weekdays, «har hafta»/«har dushanba» '
              '= weekly (day o‘sha hafta kunining eng yaqin sanasi), «kun ora»/«ikki kunda bir»/«через день» = alt, '
              'bir nechta hafta kuni aytilsa (masalan «dushanba, chorshanba va juma») = w: va kun raqamlari o‘sish '
              'tartibida (0 dushanba … 6 yakshanba; masalan w:024), «har oy» yoki «har oyning 5-sanasida» = m:5 (sana '
              'aytilmasa bugungi sana raqami), aks holda bo‘sh satr.\n'
              'priority — ' + PRIORITY_HINT + '\n'
              'Vaqt mintaqasi: Toshkent (UTC+5).')


def parse_task(text, instant):
    """«ertaga 18:00 da sport» → {'category','title','day','time','repeat','priority'}; tushunmasa — None."""
    system = ('Sen shaxsiy rejalashtirish ilovasining yordamchisisan. Foydalanuvchi yozgan bitta gapdan vazifa ajratasan. '
              + RULES)
    prompt = 'Kalendar:\n%s\n\nFoydalanuvchi yozdi: %s' % (calendar(instant.date()), text)
    return clean_task(ask(system, prompt, TASK_SCHEMA, 'low', FAST), instant)


VOICE_SCHEMA = {'type': 'OBJECT', 'properties': {'tasks': {'type': 'ARRAY', 'items': TASK_SCHEMA}}, 'required': ['tasks']}


def parse_voice(data, mime, instant):
    """Ovozli xabardan 1–5 ta vazifa. AI javob bermasa — None, vazifa eshitilmasa — []."""
    system = ('Sen shaxsiy rejalashtirish ilovasining yordamchisisan. Foydalanuvchi ovozli xabar yubordi. Unda aytilgan '
              'vazifalarni ajrat: har bir alohida ish — alohida vazifa, ko‘pi bilan 5 ta. Aytilmagan ishni o‘ylab topma; '
              'ovoz tushunarsiz bo‘lsa yoki vazifa bo‘lmasa, tasks bo‘sh ro‘yxat bo‘lsin.\n' + RULES)
    answer = ask(system, 'Kalendar:\n%s\n\nOvozli xabarni tingla.' % calendar(instant.date()), VOICE_SCHEMA, 'low',
                 (25, 50), (data, mime))
    if answer is None:
        return None
    found = [clean_task(item, instant) for item in answer.get('tasks') or [] if isinstance(item, dict)]
    return [task for task in found if task][:5]


def clean_task(data, instant):
    """AI javobini tekshiradi: noto'g'ri sana, vaqt yoki takrorlanish tashlab yuboriladi."""
    if not data:
        return None
    today = instant.date()
    title = str(data.get('title') or '').strip()[:300]
    if not title or data.get('category') not in ('work', 'career', 'family', 'personal'):
        return None
    day, clock, repeat = data.get('day') or None, data.get('time') or None, data.get('repeat') or None
    if repeat is not None and not valid_repeat(repeat):
        repeat = None
    try:
        day = date.fromisoformat(day).isoformat() if day else None
    except ValueError:
        day = None
    if day and day < today.isoformat():
        day = today.isoformat()
    if clock and not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', clock):
        clock = None
    if repeat and not day:
        day = today.isoformat()
    if clock and not day:
        day = today.isoformat()
    if clock and not repeat and day == today.isoformat() and clock <= instant.strftime('%H:%M'):
        # «9:00 da …» deb kunduzi yozilgan bo'lsa, ertangi 9:00 nazarda tutilgan.
        day = (today + timedelta(days=1)).isoformat()
    return {'category': data['category'], 'title': title, 'day': day, 'time': clock, 'repeat': repeat,
            'priority': PRIORITY_CODES.get(data.get('priority'))}


RATE_SCHEMA = {
    'type': 'OBJECT',
    'properties': {'items': {'type': 'ARRAY', 'items': {
        'type': 'OBJECT',
        'properties': {'id': {'type': 'INTEGER'}, 'priority': {'type': 'STRING', 'enum': ['high', 'medium', 'low']}},
        'required': ['id', 'priority']}}},
    'required': ['items'],
}


def rate_priorities(rows):
    """Bir nechta vazifaga bitta so'rovda muhimlik qo'yadi: {id: 1|2|3}. Xato bo'lsa — None."""
    if not rows:
        return {}
    system = ('Sen shaxsiy rejalashtirish ilovasining yordamchisisan. Har bir vazifaga muhimlik qo‘y.\n'
              + PRIORITY_HINT + '\nBo‘limlar: ' + CATEGORY_HINT + '. Faqat berilgan id larni qaytar.')
    prompt = 'Vazifalar:\n' + '\n'.join('id=%d | %s | bo‘lim: %s' % (r['id'], r['title'], r['category']) for r in rows)
    data = ask(system, prompt, RATE_SCHEMA, 'low')
    if not data:
        return None
    ids = {r['id'] for r in rows}
    return {item['id']: PRIORITY_CODES[item['priority']] for item in data.get('items', [])
            if isinstance(item, dict) and item.get('id') in ids and item.get('priority') in PRIORITY_CODES}


def task_lines(rows, today):
    lines = []
    for r in rows:
        when = 'sanasiz' if not r['day'] else ('muddati o‘tgan (%s)' % r['day'] if r['day'] < today else r['day'])
        lines.append('id=%d | %s | bo‘lim: %s | %s%s%s%s' % (r['id'], r['title'], r['category'], when,
                                                         ' | soat ' + r['reminder'][11:16] if r['reminder'] else '',
                                                         ' | doimiy' if r['repeat'] else '',
                                                         ' | muhimligi yuqori' if 'priority' in r.keys() and r['priority'] == 1 else ''))
    return '\n'.join(lines)


FOCUS_SCHEMA = {
    'type': 'OBJECT',
    'properties': {'focus': {'type': 'ARRAY', 'items': {'type': 'INTEGER'}}, 'message': {'type': 'STRING'}},
    'required': ['focus', 'message'],
}


def no_ids(text):
    """AI ba'zan vazifaning ichki raqamini ham yozib yuboradi («(id: 154)») — foydalanuvchiga keraksiz."""
    return re.sub(r'\s*[(\[]\s*id\s*[:=№]?\s*\d+(?:\s*,\s*(?:id\s*[:=]?\s*)?\d+)*\s*[)\]]', '', str(text or ''), flags=re.I).strip()


def plan_day(rows, today, stats):
    """Ertalab: bugungi ishlardan eng muhim 1–3 tasi va bitta qisqa ruhlantiruvchi gap."""
    if not rows:
        return None
    system = ('Sen samaradorlik bo‘yicha murabbiysan. Foydalanuvchining bugungi ishlaridan eng muhim 1–3 tasini tanla: '
              'muhimligi yuqorilar, muddati o‘tganlar, aniq vaqti borlar va ish/oila uchun oqibati kattalar ustun. Ro‘yxatda yo‘q id yozma.\n'
              'message — o‘zbek tilida 1–2 qisqa gap, samimiy va aniq: nima uchun aynan shular va qaysi biridan boshlash. '
              'Umumiy nasihat, emoji to‘plami va «siz qila olasiz» kabi bo‘sh gaplar yozma.')
    prompt = 'Bugun: %s, %s.\nHaftalik ball: %s, seriya: %s kun.\nIshlar:\n%s' % (
        today.isoformat(), WEEKDAYS[today.weekday()], stats.get('score'), stats.get('streak'), task_lines(rows, today.isoformat()))
    data = ask(system, prompt, FOCUS_SCHEMA)
    if not data:
        return None
    ids = {r['id'] for r in rows}
    focus = [i for i in data.get('focus', []) if i in ids][:3]
    message = no_ids(data.get('message'))[:400]
    return {'focus': focus, 'message': message} if focus or message else None


ADVICE_SCHEMA = {'type': 'OBJECT', 'properties': {'advice': {'type': 'STRING'}}, 'required': ['advice']}


def evening_advice(done, left, tomorrow, stats, today):
    """Kechqurun: bugungi kun tahlili va ertangi kun uchun 2–3 gaplik aniq maslahat."""
    system = ('Sen samaradorlik bo‘yicha murabbiysan. Foydalanuvchining bugungi natijasi va ertangi rejasiga qarab '
              'o‘zbek tilida 2–3 qisqa gaplik shaxsiy maslahat yoz. Aniq bo‘l: qaysi ish qolib ketayotganini, '
              'ertaga yuk qanday bo‘lishini va nimadan boshlash kerakligini nomi bilan ayt. Agar biror bo‘lim '
              '(masalan oila) e’tiborsiz qolayotgan bo‘lsa, buni yumshoq eslat. Yaxshi kun bo‘lsa, qisqa maqta. '
              'Umumiy nasihat va bo‘sh motivatsion gaplar yozma; ro‘yxat emas, oddiy matn.')
    week = ', '.join('%s: %d' % (d['short'], d['done']) for d in stats['days'][7:])
    prompt = ('Bugun: %s, %s.\nBajarildi (%d): %s\nQoldi (%d):\n%s\nErtaga rejada (%d):\n%s\n'
              'Haftalik ball: %s (%s), bajarilgan/kun: %s, seriya: %s kun, kechikkanlar: %s.\nBo‘limlar (7 kun): %s') % (
        today.isoformat(), WEEKDAYS[today.weekday()], len(done), '; '.join(r['title'] for r in done) or '—',
        len(left), task_lines(left, today.isoformat()) or '—', len(tomorrow), task_lines(tomorrow, today.isoformat()) or '—',
        stats.get('score'), stats.get('trend'), week, stats.get('streak'), stats.get('overdue'),
        ', '.join('%s: %d bajarildi, %d ochiq' % (c['key'], c['done'], c['open']) for c in stats['categories']))
    data = ask(system, prompt, ADVICE_SCHEMA)
    advice = no_ids((data or {}).get('advice'))
    return advice[:600] or None


STEPS_SCHEMA = {'type': 'OBJECT', 'properties': {'steps': {'type': 'ARRAY', 'items': {'type': 'STRING'}}},
                'required': ['steps']}


def split_task(title):
    """Katta ishni 2–5 ta kichik, aniq qadamga bo'ladi."""
    system = ('Katta vazifani 2–5 ta kichik, aniq, bajarsa bo‘ladigan qadamga bo‘l. Har bir qadam o‘zbek tilida, '
              'qisqa (60 belgigacha), fe’l bilan boshlanadi, tartib bo‘yicha. Vazifa allaqachon kichik bo‘lsa, '
              '2 ta qadam yetarli.')
    data = ask(system, 'Vazifa: ' + title, STEPS_SCHEMA, 'low', FAST)
    steps = [str(s).strip()[:120] for s in (data or {}).get('steps', []) if str(s).strip()]
    return steps[:5] or None
