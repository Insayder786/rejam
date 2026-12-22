"""Doimiy ishlar (odatlar): har birining seriyasi, bajarilish foizi, 8 haftalik xaritasi va o'sish grafigi.

Ma'lumot bazada allaqachon bor: doimiy ish bajarilganda uning o'sha kungi nusxasi arxivga
`rep:<id>:<kun>` manbasi bilan tushadi. Shu nusxalar — bajarilgan kunlar; rejadagi kunlar esa
takrorlanish qoidasidan hisoblanadi.
"""
from datetime import date, timedelta

from storage import fits, now, repeat_label

WEEKS = 8
GOAL = 66  # Tadqiqotlarga ko'ra, yangi odat o'rtacha 66 marta takrorlanganda avtomatik bo'lib qoladi.
DAYS = ('dushanba', 'seshanba', 'chorshanba', 'payshanba', 'juma', 'shanba', 'yakshanba')
MONTHS = ('yan', 'fev', 'mar', 'apr', 'may', 'iyn', 'iyl', 'avg', 'sen', 'okt', 'noy', 'dek')
LOOKBACK = 400


def short(day):
    return '%d-%s' % (day.day, MONTHS[day.month - 1])


def states(row, log, today):
    """Har bir kun holati: done — bajarildi, miss — o'tkazib yuborildi, off — reja yo'q, today — bugun navbatda."""
    base = date.fromisoformat(row['day']) if row['day'] else today
    done_days = [date.fromisoformat(d) for d in log]
    start = date.fromisoformat(row['since']) if row['since'] else today
    if done_days:
        start = min(start, min(done_days))
    first = max(start, today - timedelta(days=LOOKBACK))
    result = {}
    day = first
    while day <= today:
        key = day.isoformat()
        if key in log:
            result[key] = 'done'
        elif day == today and row['day'] == key:
            result[key] = 'today'
        elif day < today and fits(row['repeat'], base, day):
            result[key] = 'miss'
        else:
            result[key] = 'off'
        day += timedelta(days=1)
    return result, start


def streaks(marks, today):
    """Joriy seriya (bugun hali bajarilmagan bo'lsa ham kechagacha uziladi) va eng uzun seriya."""
    current, counting, best, run = 0, True, 0, 0
    for key in sorted(marks):
        state = marks[key]
        if state == 'done':
            run += 1
            best = max(best, run)
        elif state == 'miss':
            run = 0
    for key in sorted(marks, reverse=True):
        state = marks[key]
        if state == 'done' and counting:
            current += 1
        elif state == 'miss':
            counting = False
            break
    return current, best


def rate(marks, since):
    done = sum(1 for k, v in marks.items() if k >= since and v == 'done')
    miss = sum(1 for k, v in marks.items() if k >= since and v == 'miss')
    return round(100 * done / (done + miss)) if done + miss else None, done, done + miss


def report(store, owner, today=None):
    today = today or now().date()
    monday = today - timedelta(days=today.weekday())
    grid_start = monday - timedelta(weeks=WEEKS - 1)
    week_starts = [grid_start + timedelta(weeks=i) for i in range(WEEKS)]
    items, weekly = [], [[0, 0] for _ in week_starts]
    for row in store.habits(owner):
        log = store.habit_log(owner, row['id'])
        marks, start = states(row, log, today)
        current, best = streaks(marks, today)
        pct30, done30, planned30 = rate(marks, (today - timedelta(days=29)).isoformat())
        grid = []
        for i in range(WEEKS * 7):
            day = grid_start + timedelta(days=i)
            grid.append(marks.get(day.isoformat(), 'future' if day > today else 'off'))
        for w, ws in enumerate(week_starts):
            for i in range(7):
                state = marks.get((ws + timedelta(days=i)).isoformat())
                if state == 'done':
                    weekly[w][0] += 1
                    weekly[w][1] += 1
                elif state == 'miss':
                    weekly[w][1] += 1
        label = repeat_label(row['repeat'])
        if row['repeat'] == 'weekly' and row['day']:
            label += ' (' + DAYS[date.fromisoformat(row['day']).weekday()] + ')'
        items.append({
            'id': row['id'], 'title': row['title'], 'category': row['category'], 'repeat': label,
            'time': row['reminder'][11:16] if row['reminder'] else None,
            'next': row['day'], 'due': bool(row['day'] and row['day'] <= today.isoformat()),
            'done_today': log.get(today.isoformat()),
            'streak': current, 'best': best, 'rate30': pct30, 'done30': done30, 'planned30': planned30,
            'total': len(log), 'goal': GOAL, 'since': start.isoformat(),
            'last14': [marks.get((today - timedelta(days=13 - i)).isoformat(), 'off') for i in range(14)],
            'grid': grid,
        })
    weeks = [{'start': ws.isoformat(), 'label': short(ws), 'done': d, 'planned': p,
              'pct': round(100 * d / p) if p else None} for ws, (d, p) in zip(week_starts, weekly)]
    done_now = sum(1 for h in items if h['done_today'])
    due_now = sum(1 for h in items if h['due']) + done_now
    return {'items': items, 'weeks': weeks, 'grid_start': grid_start.isoformat(),
            'today_done': done_now, 'today_planned': due_now, 'trend': trend(weeks)}


def trend(weeks):
    """Bu hafta (hozirgacha) o'tgan haftaga nisbatan: «↑ +15%» kabi qisqa izoh."""
    this, last = weeks[-1]['pct'], weeks[-2]['pct'] if len(weeks) > 1 else None
    if this is None or last is None:
        return None
    diff = this - last
    if diff >= 5:
        return {'dir': 'up', 'text': 'O‘tgan haftadan +%d%% yaxshi' % diff}
    if diff <= -5:
        return {'dir': 'down', 'text': 'O‘tgan haftadan %d%% past' % -diff}
    return {'dir': 'flat', 'text': 'O‘tgan hafta darajasida'}


def text(data):
    """Botdagi «🔁 Doimiy ishlar» xabari."""
    icons = {'done': '🟩', 'miss': '🟥', 'off': '▫️', 'today': '⬜'}
    if not data['items']:
        return ('🔁 Doimiy ishlar\n\nHali doimiy ish yo‘q. Masalan, «har kuni 7:00 da sport» deb yozing '
                'yoki ➕ Vazifa qo‘shish → 🔁 Doimiy ni tanlang.\n\nBu yerda har bir odatingizning seriyasi '
                'va o‘sish grafigi ko‘rinadi.')
    lines = ['🔁 Doimiy ishlar · bugun %d/%d' % (data['today_done'], data['today_planned'])]
    if data['trend']:
        lines.append(('📈 ' if data['trend']['dir'] == 'up' else '📉 ' if data['trend']['dir'] == 'down' else '➡️ ')
                     + data['trend']['text'])
    for h in data['items']:
        state = '✅' if h['done_today'] else ('⏳' if h['due'] else '💤')
        stat = '🔥 %d' % h['streak'] if h['streak'] else 'seriya yo‘q'
        if h['rate30'] is not None:
            stat += ' · 30 kun: %d%%' % h['rate30']
        lines.append('\n%s %s\n%s · %s\n%s  (so‘nggi 14 kun)\n🌱 Odat: %d/%d marta' % (
            state, h['title'], h['repeat'] + (', ' + h['time'] if h['time'] else ''), stat,
            ''.join(icons[s] for s in h['last14']), min(h['total'], h['goal']), h['goal']))
    lines.append('\n🟩 bajarildi · 🟥 o‘tkazib yuborildi · ⬜ bugun navbatda · ▫️ reja yo‘q')
    return '\n'.join(lines)
