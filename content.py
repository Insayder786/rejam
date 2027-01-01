"""Kontent reja: bo'limlar (brendlar), oylik limit, g'oyalar va jadvaldan ortda qolish hisobi.

Bo'lim nomlari kodda emas, bazada turadi: har kim o'zinikini ilovadan qo'shadi.
Ball ham, bot xabarlari ham, ilova ham shu bitta hisobdan foydalanadi.
"""
import calendar
import os
import re
from datetime import date, datetime, timedelta

from storage import TZ, now

# Bosqichlar: ssenariysi yozilyapti → syomkasi qilingan → chiqqan. Montaj alohida bosqich emas.
STATUSES = ('script', 'shot', 'posted')
COLORS = ('pink', 'red', 'violet', 'blue', 'green', 'amber', 'teal', 'slate')
MONTHS = ('yanvar', 'fevral', 'mart', 'aprel', 'may', 'iyun', 'iyul', 'avgust', 'sentabr', 'oktabr', 'noyabr', 'dekabr')
BRAND_FIELDS = ('name', 'emoji', 'color', 'goal')
MAX_BODY = 20000
POSTED_SHOWN = 200  # Ilovaga yuboriladigan chiqqan kontentlar soni.


def enabled():
    """REJAM_CONTENT=0 bo'lsa kontent reja umuman ko'rinmaydi (ommaviy bot uchun)."""
    return os.environ.get('REJAM_CONTENT', '1').strip() != '0'


class Invalid(ValueError):
    """Foydalanuvchiga ko'rsatiladigan xato."""


def parse_brand(data):
    name = str(data.get('name') or '').strip()
    if not 1 <= len(name) <= 40:
        raise Invalid('Bo‘lim nomini yozing (40 belgigacha).')
    emoji = str(data.get('emoji') or '').strip()[:8] or '🎬'
    color = data.get('color') if data.get('color') in COLORS else COLORS[0]
    try:
        goal = int(data.get('goal'))
    except (TypeError, ValueError):
        goal = 0
    if not 1 <= goal <= 90:
        raise Invalid('Oylik limit 1 dan 90 gacha bo‘lsin.')
    return {'name': name, 'emoji': emoji, 'color': color, 'goal': goal}


def parse_link(value):
    """«docs.google.com/…» ham, «https://…» ham bo'ladi; boshqa turdagi havola (masalan, javascript:) o'tmaydi."""
    link = str(value or '').strip()
    if not link:
        return None
    if not re.match(r'[a-z][a-z0-9+.-]*:', link, re.I) or re.match(r'[\w.-]+\.\w+:\d', link):
        link = 'https://' + link
    if len(link) > 2000 or not re.fullmatch(r'https?://[^\s/.]+\.[^\s]+', link, re.I):
        raise Invalid('Link noto‘g‘ri. Masalan: https://docs.google.com/…')
    return link


def parse_day(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise Invalid('Sana noto‘g‘ri.') from None


def parse_item(store, owner, data):
    title = str(data.get('title') or '').strip()
    if not 1 <= len(title) <= 200:
        raise Invalid('Sarlavhani yozing (200 belgigacha).')
    if not isinstance(data.get('brand'), int) or not brand(store, owner, data['brand']):
        raise Invalid('Bo‘limni tanlang.')
    note = str(data.get('note') or '').strip()
    if len(note) > 3000:
        raise Invalid('G‘oya 3000 belgidan oshmasin. Uzun matnni «Ssenariy»ga yozing.')
    status = data.get('status') or 'script'
    if status not in STATUSES:
        raise Invalid('Holat noto‘g‘ri.')
    item = {'title': title, 'brand': data['brand'], 'note': note, 'link': parse_link(data.get('link')),
            'day': parse_day(data.get('day')), 'status': status}
    if 'body' in data:  # Yuborilmagan bo'lsa, saqlangan matnga tegilmaydi.
        item['body'] = str(data['body'] or '').strip()
        if len(item['body']) > MAX_BODY:
            raise Invalid('Matn 20 000 belgidan oshmasin. Uzunrog‘ini Google Docs’da saqlab, linkini qo‘ying.')
    return item


def posted_stamp(day):
    """Chiqqan vaqt: bugun bo'lsa hozir, o'tgan kun bo'lsa o'sha kunning tushi."""
    instant = now()
    if not day or day == instant.date().isoformat():
        return instant.isoformat()
    if day > instant.date().isoformat():
        raise Invalid('Hali kelmagan kunda chiqqan bo‘lishi mumkin emas.')
    return datetime.fromisoformat(day + 'T12:00').replace(tzinfo=TZ).isoformat()


# ---------- baza ----------

def brands(store, owner):
    return store.db.execute('SELECT * FROM brands WHERE owner=? AND deleted IS NULL ORDER BY id', (owner,)).fetchall()


def brand(store, owner, brand_id):
    return store.db.execute('SELECT * FROM brands WHERE owner=? AND id=? AND deleted IS NULL', (owner, brand_id)).fetchone()


def add_brand(store, owner, data):
    values = parse_brand(data)
    if len(brands(store, owner)) >= 12:
        raise Invalid('12 tadan ortiq bo‘lim qo‘shib bo‘lmaydi.')
    with store.db:
        cur = store.db.execute('INSERT INTO brands (owner,name,emoji,color,goal,since) VALUES (?,?,?,?,?,?)',
                               (owner, *(values[k] for k in BRAND_FIELDS), now().date().isoformat()))
    return cur.lastrowid


def edit_brand(store, owner, brand_id, data):
    values = parse_brand(data)
    with store.db:
        store.db.execute('UPDATE brands SET name=?, emoji=?, color=?, goal=? WHERE owner=? AND id=?',
                         (*(values[k] for k in BRAND_FIELDS), owner, brand_id))


def mark_deleted(store, table, owner, row_id, deleted):
    """Kontent ham, bo'lim ham darrov o'chmaydi — «Qaytarish» bilan tiklanadi."""
    assert table in ('brands', 'contents')
    with store.db:
        cur = store.db.execute('UPDATE %s SET deleted=? WHERE owner=? AND id=?' % table,
                               (now().isoformat() if deleted else None, owner, row_id))
    return cur.rowcount > 0


def get(store, owner, item_id):
    return store.db.execute('''SELECT c.* FROM contents c JOIN brands b ON b.id=c.brand AND b.deleted IS NULL
        WHERE c.owner=? AND c.id=? AND c.deleted IS NULL''', (owner, item_id)).fetchone()


def add(store, owner, data, source):
    item = parse_item(store, owner, data)
    posted = posted_stamp(parse_day(data.get('posted'))) if item['status'] == 'posted' else None
    with store.db:
        store.db.execute('''INSERT OR IGNORE INTO contents (owner,brand,title,note,body,link,day,status,created,posted_at,source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)''', (owner, item['brand'], item['title'], item['note'], item.get('body', ''),
                                              item['link'], item['day'], item['status'], now().isoformat(), posted, source))
    return store.db.execute('SELECT id FROM contents WHERE source=?', (source,)).fetchone()[0]


def edit(store, owner, row, data):
    item = parse_item(store, owner, data)
    posted = None
    if item['status'] == 'posted':
        day = parse_day(data.get('posted'))
        # Sanasi o'zgarmagan bo'lsa, aniq chiqqan vaqti saqlanadi.
        keep = row['posted_at'] and day in (None, row['posted_at'][:10])
        posted = row['posted_at'] if keep else posted_stamp(day)
    with store.db:
        store.db.execute('''UPDATE contents SET title=?, brand=?, note=?, link=?, day=?, status=?, posted_at=?, body=?
            WHERE owner=? AND id=?''', (item['title'], item['brand'], item['note'], item['link'], item['day'], item['status'],
                                       posted, item.get('body', row['body']), owner, row['id']))


def set_stage(store, owner, row, status):
    """Bir bosishda boshqa bosqichga. Ikki marta bosilsa ham chiqqan vaqti o'zgarmaydi."""
    if status not in STATUSES:
        raise Invalid('Holat noto‘g‘ri.')
    with store.db:
        store.db.execute('UPDATE contents SET status=?, posted_at=? WHERE owner=? AND id=?',
                         (status, (row['posted_at'] or now().isoformat()) if status == 'posted' else None, owner, row['id']))


def posted_days(store, owner):
    """{kun: chiqqan kontent soni} — seriya va grafik uchun; o'chirilgan bo'lim tarixi ham sanaladi."""
    return dict(store.db.execute('''SELECT substr(posted_at,1,10), COUNT(*) FROM contents
        WHERE owner=? AND status='posted' AND deleted IS NULL GROUP BY 1''', (owner,)).fetchall())


def open_items(store, owner):
    return store.db.execute('''SELECT c.* FROM contents c JOIN brands b ON b.id=c.brand AND b.deleted IS NULL
        WHERE c.owner=? AND c.deleted IS NULL AND c.status!='posted'
        ORDER BY c.day IS NULL, c.day, c.status DESC, c.id DESC''', (owner,)).fetchall()


# ---------- hisob ----------

def pace(store, owner, today=None):
    """Oylik holat: har bo'limda nechta chiqdi va shu kungacha nechta chiqishi kerak edi.

    Limit oy kunlariga teng taqsimlanadi va faqat tugagan kunlar sanaladi, shuning uchun bugungi kun hali jarima emas.
    Oy o'rtasida qo'shilgan bo'limdan qo'shilgan kunidan boshlab talab qilinadi.
    """
    today = today or now().date()
    first = today.replace(day=1)
    length = calendar.monthrange(today.year, today.month)[1]
    before = (first - timedelta(days=1)).strftime('%Y-%m')
    counts = {(r[0], r[1]): r[2] for r in store.db.execute('''SELECT brand, substr(posted_at,1,7), COUNT(*) FROM contents
        WHERE owner=? AND status='posted' AND deleted IS NULL AND posted_at>=? GROUP BY 1, 2''', (owner, before))}
    rows = []
    for b in brands(store, owner):
        start = max(first, date.fromisoformat(b['since']))
        expected = b['goal'] * max(0, (today - start).days) // length
        posted = counts.get((b['id'], today.strftime('%Y-%m')), 0)
        rows.append({'id': b['id'], 'name': b['name'], 'emoji': b['emoji'], 'color': b['color'], 'goal': b['goal'],
                     'posted': posted, 'expected': expected, 'behind': max(0, expected - posted),
                     'left': max(0, b['goal'] - posted), 'prev': counts.get((b['id'], before), 0)})
    expected = sum(r['expected'] for r in rows)
    # Bitta bo'limdagi ortiqcha kontent boshqasining qarzini yopmaydi.
    kept = sum(min(r['expected'], r['posted']) for r in rows)
    return {'month': MONTHS[today.month - 1], 'days_left': length - today.day + 1, 'brands': rows,
            'posted': sum(r['posted'] for r in rows), 'goal': sum(r['goal'] for r in rows), 'expected': expected,
            'behind': sum(r['behind'] for r in rows), 'pct': round(100 * kept / expected) if expected else None}


def as_json(row):
    return {'id': row['id'], 'brand': row['brand'], 'title': row['title'], 'note': row['note'], 'link': row['link'],
            'day': row['day'], 'status': row['status'], 'posted': row['posted_at'][:10] if row['posted_at'] else None,
            'text': bool(row['body'])}  # Matnning o'zi faqat ochilganda yuklanadi: sahifa yengil qoladi.


def report(store, owner, today=None):
    posted = store.db.execute('''SELECT c.* FROM contents c JOIN brands b ON b.id=c.brand AND b.deleted IS NULL
        WHERE c.owner=? AND c.deleted IS NULL AND c.status='posted' ORDER BY c.posted_at DESC, c.id DESC LIMIT ?''',
        (owner, POSTED_SHOWN)).fetchall()
    return dict(pace(store, owner, today), items=[as_json(r) for r in list(open_items(store, owner)) + list(posted)])


# ---------- bot matnlari ----------

def due(store, owner, today):
    """Bugun yoki undan oldin chiqishi kerak bo'lib, hali chiqmaganlari."""
    return [r for r in open_items(store, owner) if r['day'] and r['day'] <= today.isoformat()]


def behind_line(p):
    late = [b for b in p['brands'] if b['behind']]
    if not late:
        return None
    return '⚠️ Jadvaldan ortda: ' + ', '.join('%s %s — %d ta' % (b['emoji'], b['name'], b['behind']) for b in late)


def lines(store, owner, today):
    """Ertalabki va kunduzgi xabarga: bugun nima chiqishi kerak. Hammasi joyida bo'lsa — bo'sh."""
    p = pace(store, owner, today)
    names = {b['id']: b for b in p['brands']}
    out = []
    for r in due(store, owner, today)[:6]:
        b = names[r['brand']]
        out.append('🎬 %s — %s %s · %s%s' % (r['title'][:80], b['emoji'], b['name'], 'syomkasi tayyor' if r['status'] == 'shot' else 'syomka qilinmagan',
                                            ' (kechikdi)' if r['day'] < today.isoformat() else ''))
    if behind_line(p):
        out.append(behind_line(p))
    return out


def text(store, owner, today=None):
    p = pace(store, owner, today)
    if not p['brands']:
        return ('🎬 Kontent reja\n\nHali bo‘lim yo‘q. Ilovani ochib, brendlaringizni (masalan: Instagram, YouTube) '
                'va oylik limitini qo‘shing.')
    out = ['🎬 Kontent — %s: %d/%d chiqdi, oy oxirigacha %d kun' % (p['month'], p['posted'], p['goal'], p['days_left']), '']
    for b in p['brands']:
        full = round(10 * min(1, b['posted'] / b['goal']))
        out.append('%s %s\n%s %d/%d%s' % (b['emoji'], b['name'], '▰' * full + '▱' * (10 - full), b['posted'], b['goal'],
                                          ' · ⚠️ %d ta ortda' % b['behind'] if b['behind'] else ' ✅'))
    stages = [r['status'] for r in open_items(store, owner)]
    out.append('\n📝 Ssenariy: %d ta · 🎥 Syomka: %d ta' % (stages.count('script'), stages.count('shot')) if stages
               else '\n📝 Ssenariylar tugagan — bugun bitta mavzu yozib qo‘ying')
    return '\n'.join(out)
