"""Natijalar: haftalik ball, seriya, yo'nalish va maslahatlar — hammasi foydalanuvchining o'z ma'lumotidan.

Bot ham, ilova ham shu bitta hisobdan foydalanadi, shuning uchun raqamlar hamma joyda bir xil.
"""
from collections import defaultdict
from datetime import date, timedelta

import content
from storage import now

WEEKDAYS = ('dushanba', 'seshanba', 'chorshanba', 'payshanba', 'juma', 'shanba', 'yakshanba')
SHORT = ('Du', 'Se', 'Ch', 'Pa', 'Ju', 'Sh', 'Ya')
# Daraja: jami bajarilgan ishlar soni bo'yicha.
LEVELS = ((0, '🌱 Boshlovchi'), (20, '🚶 Harakatchan'), (60, '🏃 Intizomli'), (150, '🏅 Usta'), (300, '🏆 Chempion'))
# Kontent bo'limlari bo'lsa, umumiy ballning shuncha qismi oylik limitga rioya qilishdan keladi.
CONTENT_SHARE = 0.4
LABELS = {5: 'A’lo', 4: 'Yaxshi', 3: 'O‘rtacha', 2: 'Sust', 1: 'Qiyin hafta'}
TRENDS = {'up': '↗ Yaxshi tomonga ketyapsiz', 'down': '↘ Sur’at pasaymoqda', 'flat': '→ Barqaror'}


def stars(score):
    return 5 if score >= 90 else 4 if score >= 75 else 3 if score >= 55 else 2 if score >= 35 else 1


def plural_days(n):
    return '%d kun' % n


def report(store, owner, names, today=None):
    """`names` — bo'lim nomlari ({'work': '💼 Ish', ...})."""
    today = today or now().date()
    iso = today.isoformat()
    done = defaultdict(int)
    week_by_cat = defaultdict(int)
    week_start = (today - timedelta(days=6)).isoformat()
    for day, category, count in store.done_counts(owner, (today - timedelta(days=59)).isoformat()):
        done[day] += count
        if day >= week_start:
            week_by_cat[category] += count
    plan = content.pace(store, owner, today)
    posted = content.posted_days(store, owner)
    for day, count in posted.items():
        done[day] += count  # Chiqqan kontent ham bajarilgan ish: seriya va grafikda sanaladi.
    missed = store.missed_by_day(owner, (today - timedelta(days=13)).isoformat())

    days = []
    for back in range(13, -1, -1):
        d = today - timedelta(days=back)
        key = d.isoformat()
        # Bugun hali tugamagan: qolgan ishlar kun yakunida hisoblanadi.
        days.append({'day': key, 'short': SHORT[d.weekday()], 'done': done[key],
                     'missed': None if back == 0 else missed.get(key)})
    week, prev = days[7:], days[:7]

    open_rows = store.open_tasks(owner)
    overdue = sorted((r for r in open_rows if r['day'] and r['day'] < iso), key=lambda r: (r['day'], r['id']))
    done7, prev7 = sum(d['done'] for d in week), sum(d['done'] for d in prev)
    known = [d['missed'] for d in week[:-1] if d['missed'] is not None]
    # Kun yakunlari hali yig'ilmagan bo'lsa (yangi o'rnatilgan), hozir muddati o'tganlar hisobga olinadi.
    missed7 = sum(known) if known else len(overdue)
    active = sum(1 for d in week if d['done'])
    rate = done7 / (done7 + missed7) if done7 + missed7 else None
    work = round(100 * (0.7 * rate + 0.3 * active / 7)) if rate is not None else None
    if work is None or plan['pct'] is None:
        score = plan['pct'] if work is None else work
    else:
        score = round((1 - CONTENT_SHARE) * work + CONTENT_SHARE * plan['pct'])

    if prev7 == 0 and done7 == 0:
        trend = 'flat'
    elif done7 >= prev7 * 1.15 and done7 - prev7 >= 2:
        trend = 'up'
    elif done7 <= prev7 * 0.85 and prev7 - done7 >= 2:
        trend = 'down'
    else:
        trend = 'flat'

    streak, day = 0, today if done[iso] else today - timedelta(days=1)
    while done[day.isoformat()]:
        streak += 1
        day -= timedelta(days=1)

    by_weekday = defaultdict(int)
    for back in range(28):
        d = today - timedelta(days=back)
        by_weekday[d.weekday()] += done[d.isoformat()]
    best_day = max(by_weekday, key=by_weekday.get) if sum(by_weekday.values()) >= 7 else None

    total = store.done_total(owner) + sum(posted.values())
    level = [name for need, name in LEVELS if total >= need][-1]
    nxt = next(((need, name) for need, name in LEVELS if total < need), None)

    tomorrow = (today + timedelta(days=1)).isoformat()
    planned = sum(1 for r in open_rows if r['day'] == tomorrow)
    carry = sum(1 for r in open_rows if r['day'] and r['day'] <= iso)
    average = sum(d['done'] for d in days) / 14

    categories = []
    for key, name in names.items():
        mine = [r for r in open_rows if r['category'] == key]
        categories.append({'key': key, 'name': name, 'done': week_by_cat[key], 'open': len(mine),
                           'late': sum(1 for r in mine if r['day'] and r['day'] < iso)})

    tips = []
    if overdue:
        oldest = overdue[0]
        age = (today - date.fromisoformat(oldest['day'])).days
        if age >= 2:
            tips.append('«%s» %s beri turibdi. Bugun unga 10 daqiqa ajrating — keraksiz bo‘lsa, o‘chirib '
                        'tashlang.' % (oldest['title'][:60], plural_days(age) + 'dan'))
    heavy = max(3, round(average * 1.5))
    if carry and carry + planned > heavy:
        tips.append('Bugundan %d ta ish qolgan, ertaga yana %d ta rejalashtirilgan — jami %d ta. Bu odatdagidan '
                    '(kuniga ~%s ta) ko‘p: eng muhim 3 tasini tanlang, qolganini boshqa kunga suring.'
                    % (carry, planned, carry + planned, max(1, round(average))))
    elif carry:
        tips.append('Bugun %d ta ish qolsa, ertaga jami %d ta bo‘ladi. Bittasini hoziroq yopsangiz, ertangi kun '
                    'yengilroq.' % (carry, carry + planned))
    if plan['behind']:
        b = max(plan['brands'], key=lambda b: b['behind'])
        tips.append('%s %s jadvaldan %d ta kontent ortda (%d/%d). Bugun bittasini chiqarsangiz, ball ham ko‘tariladi.'
                    % (b['emoji'], b['name'], b['behind'], b['posted'], b['goal']))
    if trend == 'up':
        tips.append('Bu hafta o‘tgan haftadan %d ta ko‘p ish bajardingiz (%d → %d). Shu sur’atda davom eting! 💪'
                    % (done7 - prev7, prev7, done7))
    elif trend == 'down':
        tips.append('Bu hafta %d ta, o‘tgan hafta %d ta ish bajarildi. Sur’atni tiklash uchun ertaga bitta '
                    'kichik ishdan boshlang.' % (done7, prev7))
    neglected = [c for c in categories if c['open'] and not c['done']]
    if neglected:
        c = max(neglected, key=lambda c: c['open'])
        tips.append('%s bo‘limiga bu hafta vaqt ajratilmadi — %d ta ish kutyapti.' % (c['name'], c['open']))
    if streak >= 3:
        tips.append('🔥 %d kun ketma-ket ish bajaryapsiz. Zanjirni uzmang — kuniga bitta ish ham yetadi.' % streak)
    elif not streak and done[(today - timedelta(days=2)).isoformat()]:
        tips.append('Kecha birorta ish yopilmadi. Bugun bitta bilan zanjirni qayta boshlang.')
    if best_day is not None:
        tips.append('Eng samarali kuningiz — %s. Muhim ishlarni shu kunga qo‘ying.' % WEEKDAYS[best_day])
    if not open_rows:
        tips.append('Ertangi kun uchun 1–3 ta ish yozib qo‘ying: reja bo‘lsa, bajarish osonroq.')

    return {
        'work': work, 'content': plan['pct'], 'content_share': round(100 * CONTENT_SHARE),
        'score': score, 'stars': stars(score) if score is not None else 0,
        'label': LABELS[stars(score)] if score is not None else 'Hali ma’lumot kam',
        'trend': trend, 'trend_text': TRENDS[trend], 'done7': done7, 'prev7': prev7, 'missed7': missed7,
        'rate': round(rate * 100) if rate is not None else None, 'active': active, 'streak': streak,
        'days': days, 'categories': categories, 'overdue': len(overdue),
        'level': level, 'total': total, 'next_level': {'need': nxt[0] - total, 'name': nxt[1]} if nxt else None,
        'tomorrow': {'planned': planned, 'carry': carry}, 'tips': tips,
    }


def star_text(count):
    return '★' * count + '☆' * (5 - count)


def summary_line(r):
    """Kechki hisobot uchun bitta qator."""
    if r['score'] is None:
        return None
    return '📊 Haftalik ball: %d/100 %s — %s\n%s' % (r['score'], star_text(r['stars']), r['label'], r['trend_text'])


def text(r):
    """Botdagi «📈 Natijalar» xabari: grafik emoji ustunlar bilan."""
    lines = ['📈 Natijalar — so‘nggi 7 kun', '']
    if r['score'] is not None:
        lines.append('Ball: %d/100 %s — %s' % (r['score'], star_text(r['stars']), r['label']))
    if r['content'] is not None and r['work'] is not None:
        lines.append('   ✅ ishlar %d · 🎬 kontent %d' % (r['work'], r['content']))
    lines.append(r['trend_text'] + (' (o‘tgan hafta %d → bu hafta %d ta)' % (r['prev7'], r['done7'])))
    if r['streak']:
        lines.append('🔥 Seriya: %d kun ketma-ket' % r['streak'])
    if r['rate'] is not None:
        lines.append('✅ Bajarildi: %d ta · ⏳ qoldirilgan: %d ta (%d%%)' % (r['done7'], r['missed7'], r['rate']))
    lines.append('%s · jami %d ta ish' % (r['level'], r['total'])
                 + (' · keyingi darajaga %d ta' % r['next_level']['need'] if r['next_level'] else ''))
    lines.append('')
    top = max([d['done'] for d in r['days'][7:]] + [1])
    for d in r['days'][7:]:
        bar = '▇' * round(8 * d['done'] / top) if d['done'] else '·'
        lines.append('%s %s %d' % (d['short'], bar, d['done']))
    if r['tips']:
        lines += ['', '🧠 Maslahatlar:'] + ['• ' + tip for tip in r['tips'][:3]]
    return '\n'.join(lines)
