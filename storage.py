"""Telegramdan mustaqil vazifalar ombori — kelajakdagi ilova uchun ham."""
import calendar
import hashlib
import json
import os
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone

import priority

TZ = timezone(timedelta(hours=5))


def now():
    return datetime.now(TZ)


# Doimiy vazifalar: har kuni, ish kunlari (Du–Ju), har hafta shu kuni, kun ora
# tanlangan hafta kunlari ("w:024" — dushanba, chorshanba, juma; 0 = dushanba)
# yoki har oyning shu sanasi ("m:5"; 31-sana qisqa oylarda oxirgi kunga tushadi).
REPEATS = {'daily': 'Har kuni', 'weekdays': 'Ish kunlari', 'weekly': 'Har hafta', 'alt': 'Kun ora'}
SHORT_DAYS = ('Du', 'Se', 'Ch', 'Pa', 'Ju', 'Sh', 'Ya')


def month_day(repeat):
    """'m:5' → 5; oylik bo'lmasa None."""
    value = repeat[2:] if isinstance(repeat, str) and repeat.startswith('m:') else ''
    return int(value) if value in map(str, range(1, 32)) else None


def valid_repeat(repeat):
    if repeat in REPEATS or month_day(repeat):
        return True
    return (isinstance(repeat, str) and repeat.startswith('w:') and 1 <= len(repeat) - 2 <= 7
            and repeat[2:] == ''.join(sorted(set(repeat[2:]))) and all(c in '0123456' for c in repeat[2:]))


def repeat_label(repeat):
    if repeat in REPEATS:
        return REPEATS[repeat]
    if month_day(repeat):
        return 'Har oy, %d-sana' % month_day(repeat)
    if valid_repeat(repeat):
        return ', '.join(SHORT_DAYS[int(c)] for c in repeat[2:])
    return 'Doimiy'


def fits(repeat, base, day):
    """`day` shu doimiy ishning navbatdagi kunlaridan birimi (`base` — ishning hozirgi kuni)."""
    if repeat == 'daily':
        return True
    if repeat == 'weekdays':
        return day.weekday() < 5
    if repeat == 'weekly':
        return day.weekday() == base.weekday()
    if repeat == 'alt':
        return (day - base).days % 2 == 0
    if month_day(repeat):
        return day.day == min(month_day(repeat), calendar.monthrange(day.year, day.month)[1])
    if valid_repeat(repeat):
        return str(day.weekday()) in repeat[2:]
    return True


def next_occurrence(repeat, base, start):
    """`start`dan boshlab (o'zi ham kiradi) takrorlanishga mos birinchi kun."""
    day = start
    for _ in range(32):
        if fits(repeat, base, day):
            return day
        day += timedelta(days=1)
    return start


def at_day(day, reminder):
    """Eslatmaning soatini saqlab, uni boshqa kunga ko'chiradi."""
    if not reminder or not day:
        return None
    return datetime.fromisoformat(day + 'T' + reminder[11:16]).replace(tzinfo=TZ).isoformat()


# O'chirilgan vazifaning raqami qayta berilmaydi: aks holda yangi doimiy ish eskisining tarixini, eski tugmalar esa
# begona vazifani topib olardi.
NEXT_ID = '(SELECT 1 + MAX(COALESCE((SELECT MAX(id) FROM tasks), 0), COALESCE((SELECT MAX(task) FROM trash), 0)))'


def public():
    """Ommaviy rejim (REJAM_PUBLIC=1): botdan egasi taklif qilgan odamlar ham foydalanadi, har kim faqat o'z ishini ko'radi."""
    return os.environ.get('REJAM_PUBLIC', '0').strip() == '1'


def ai_limit():
    """Ommaviy rejimda bir odamning kunlik AI so'rovlari soni (hisob bot egasidan ketadi); shaxsiy botda cheklov yo'q."""
    return int(os.environ.get('REJAM_AI_LIMIT') or 30) if public() else None


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.row_factory = sqlite3.Row
        # Bot va ilova bir vaqtda bitta bazadan foydalanadi.
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY, owner INTEGER NOT NULL,
                category TEXT NOT NULL, title TEXT NOT NULL,
                day TEXT, reminder TEXT, reminded INTEGER NOT NULL DEFAULT 0,
                done INTEGER NOT NULL DEFAULT 0, source TEXT UNIQUE NOT NULL
            );
            -- Saytga kirish: bir martalik havolalar va brauzer seanslari (faqat xeshlari saqlanadi).
            CREATE TABLE IF NOT EXISTS logins (code TEXT PRIMARY KEY, owner INTEGER NOT NULL, expires TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, owner INTEGER NOT NULL, expires TEXT NOT NULL);
            -- Telefonga eslatma (Web Push) obunalari: har bir o'rnatilgan ilova uchun bitta qator.
            CREATE TABLE IF NOT EXISTS push_subs (endpoint TEXT PRIMARY KEY, owner INTEGER NOT NULL, data TEXT NOT NULL);
            -- Kun yakuni: o'sha kuni nechta ish bajarildi va nechtasi qoldi (natijalar grafigi uchun).
            CREATE TABLE IF NOT EXISTS days (owner INTEGER NOT NULL, day TEXT NOT NULL, done INTEGER NOT NULL,
                missed INTEGER NOT NULL, PRIMARY KEY (owner, day));
            -- Kunlik qadamlar (iPhone «Shortcuts» Apple Health'dan yuboradi).
            -- O'chirilgan vazifalar 30 kun turadi: «Qaytarish» tugmasi shu yerdan tiklaydi.
            CREATE TABLE IF NOT EXISTS trash (id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
                deleted TEXT NOT NULL, task INTEGER NOT NULL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS tasks_open ON tasks (owner, done, day);
            -- Kontent reja (content.py): bo'limlar oylik limiti bilan va ularning kontentlari.
            CREATE TABLE IF NOT EXISTS brands (id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
                name TEXT NOT NULL, emoji TEXT NOT NULL, color TEXT NOT NULL, goal INTEGER NOT NULL,
                since TEXT NOT NULL, deleted TEXT);
            CREATE TABLE IF NOT EXISTS contents (id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
                brand INTEGER NOT NULL, title TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
                link TEXT, day TEXT, status TEXT NOT NULL DEFAULT 'script', created TEXT NOT NULL, posted_at TEXT,
                deleted TEXT, source TEXT UNIQUE NOT NULL);
            -- Ommaviy rejim: taklif bilan kirganlar, bir martalik taklif havolalari (xeshi) va kunlik AI hisobi.
            CREATE TABLE IF NOT EXISTS members (owner INTEGER PRIMARY KEY, name TEXT NOT NULL, username TEXT,
                joined TEXT NOT NULL, removed TEXT);
            CREATE TABLE IF NOT EXISTS invites (code TEXT PRIMARY KEY, expires TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ai_use (owner INTEGER PRIMARY KEY, day TEXT NOT NULL, count INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS steps (owner INTEGER NOT NULL, day TEXT NOT NULL, count INTEGER NOT NULL,
                updated TEXT NOT NULL, PRIMARY KEY (owner, day));
        ''')
        # Eski bazalarda bajarilgan vaqt ustuni yo'q: arxiv uchun qo'shiladi.
        columns = [r[1] for r in self.db.execute('PRAGMA table_info(tasks)')]
        # snooze — «1 soatdan keyin» bosilganda bir martalik qo'shimcha eslatma vaqti.
        for column in ('done_at', 'repeat', 'since', 'snooze'):
            if column not in columns:
                with self.db:
                    self.db.execute('ALTER TABLE tasks ADD COLUMN %s TEXT' % column)
        # Muhimlik: 1 yuqori, 2 o'rta, 3 past; kim qo'ygani — rule (kalit so'z), ai yoki user.
        columns = [r[1] for r in self.db.execute('PRAGMA table_info(tasks)')]
        if 'priority' not in columns:
            with self.db:
                self.db.execute('ALTER TABLE tasks ADD COLUMN priority INTEGER')
                self.db.execute('ALTER TABLE tasks ADD COLUMN prio_by TEXT')
                for row in self.db.execute('SELECT id, title FROM tasks').fetchall():
                    self.db.execute("UPDATE tasks SET priority=?, prio_by='rule' WHERE id=?",
                                    (priority.guess(row['title']), row['id']))
        # Kontent bosqichlari ssenariy → syomka → chiqdi bo'ldi: eski «g'oya» va «tayyor» — ssenariy bosqichi.
        if self.db.execute("SELECT 1 FROM contents WHERE status IN ('idea','ready') LIMIT 1").fetchone():
            with self.db:
                self.db.execute("UPDATE contents SET status='script' WHERE status IN ('idea','ready')")
        # Faol kaloriya va masofa (km) keyin qo'shildi; Shortcut yubormasa — NULL.
        columns = [r[1] for r in self.db.execute('PRAGMA table_info(steps)')]
        for column in ('kcal', 'km'):
            if column not in columns:
                with self.db:
                    self.db.execute('ALTER TABLE steps ADD COLUMN %s REAL' % column)

    def get(self, key, default=None):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row[0] if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, str(value)))

    def setdefault(self, key, value):
        # Bot va sayt bir vaqtda yaratsa ham, birinchi yozilgan qiymat qoladi.
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO settings VALUES (?,?)', (key, str(value)))
        return self.get(key)

    def _own(self, owner, key):
        # Bot egasining sozlamalari eski nomida qoladi, boshqa odamlarniki o'z raqami bilan.
        return key if owner is None or str(owner) == self.get('owner') else '%s:%s' % (key, owner)

    def mine(self, owner, key, default=None):
        """Shu odamning o'z sozlamasi (xabar vaqti, yarim qolgan vazifa, bugungi xabar ketgani...)."""
        return self.get(self._own(owner, key), default)

    def set_mine(self, owner, key, value):
        self.set(self._own(owner, key), value)

    def is_admin(self, user):
        return bool(user) and str(user) == self.get('owner')

    def allowed(self, user):
        """Kirish huquqi: egasi, ommaviy rejimda esa taklif bilan kirgan va chiqarilmagan odamlar ham."""
        if self.is_admin(user):
            return True
        return bool(user) and public() and bool(self.db.execute(
            'SELECT 1 FROM members WHERE owner=? AND removed IS NULL', (user,)).fetchone())

    def members(self):
        return self.db.execute('SELECT * FROM members WHERE removed IS NULL ORDER BY joined').fetchall()

    def people(self):
        """Xabar va eslatma oladigan hamma odam."""
        admin = self.get('owner')
        first = [int(admin)] if admin else []
        return first + ([r['owner'] for r in self.members() if r['owner'] not in first] if public() else [])

    def invite(self, days=7):
        code = secrets.token_urlsafe(18)
        with self.db:
            self.db.execute('DELETE FROM invites WHERE expires<?', (now().isoformat(),))
            self.db.execute('INSERT INTO invites VALUES (?,?)', (self._hash(code), (now() + timedelta(days=days)).isoformat()))
        return code

    def join(self, owner, code, name, username=None):
        """Taklif bir marta ishlaydi: ikki kishi bir vaqtda bossa ham faqat bittasi kiradi."""
        with self.db:
            if not self.db.execute('DELETE FROM invites WHERE code=? AND expires>=?',
                                   (self._hash(code), now().isoformat())).rowcount:
                return False
            self.db.execute('INSERT OR REPLACE INTO members VALUES (?,?,?,?,NULL)', (owner, name, username, now().isoformat()))
            # Qaytib kelgan odamga o'zi yo'q paytdagi eski eslatmalar birdaniga yog'ilmasin.
            self.db.execute('UPDATE tasks SET reminded=3, snooze=NULL WHERE owner=? AND done=0 AND reminder<?',
                            (owner, now().isoformat()))
        return True

    def remove_member(self, owner):
        """Kirish darhol yopiladi (ilova va brauzerda ham); vazifalari saqlanadi — qayta taklif qilinsa, davom etadi."""
        with self.db:
            gone = self.db.execute('UPDATE members SET removed=? WHERE owner=? AND removed IS NULL',
                                   (now().isoformat(), owner)).rowcount
            if gone:
                for table in ('sessions', 'logins', 'push_subs'):
                    self.db.execute('DELETE FROM %s WHERE owner=?' % table, (owner,))
        return bool(gone)

    def ai_take(self, owner):
        """Bitta AI so'rovini hisobga oladi; bugungi chegara tugagan bo'lsa — False."""
        limit, today = ai_limit(), now().date().isoformat()
        if limit is None:
            return True
        with self.db:
            return bool(self.db.execute('''INSERT INTO ai_use VALUES (?,?,1) ON CONFLICT(owner) DO UPDATE SET
                count=CASE WHEN day=excluded.day THEN count+1 ELSE 1 END, day=excluded.day
                WHERE day!=excluded.day OR count<?''', (owner, today, limit)).rowcount)

    def add(self, owner, category, title, day, reminder, source, repeat=None, prio=None, prio_by='rule'):
        # Doimiy ish qachon boshlangani: odat grafigi shu kundan hisoblanadi.
        since = now().date().isoformat() if repeat else None
        if prio not in (1, 2, 3):
            # Muhimlik darhol kalit so'zlar bo'yicha; AI ulangan bo'lsa, fon jarayoni keyin aniqlashtiradi.
            prio, prio_by = priority.guess(title), 'rule'
        with self.db:
            self.db.execute('''INSERT OR IGNORE INTO tasks
                (id,owner,category,title,day,reminder,source,repeat,since,priority,prio_by)
                VALUES (''' + NEXT_ID + ''',?,?,?,?,?,?,?,?,?,?)''',
                (owner, category, title, day, reminder, source, repeat, since, prio, prio_by))
        return self.db.execute('SELECT id FROM tasks WHERE source=?', (source,)).fetchone()[0]

    def task(self, owner, task_id):
        return self.db.execute('SELECT * FROM tasks WHERE owner=? AND id=?', (owner, task_id)).fetchone()

    def listing(self, owner, view, today, offset=0):
        clauses, args = ['owner=?'], [owner]
        if view == 'done':
            clauses.append('done=1')
        else:
            clauses.append('done=0')
            if view == 'today':
                clauses.append('day IS NOT NULL AND day<=?')
                args.append(today)
            elif view != 'all':
                clauses.append('category=?')
                args.append(view)
        # Bugungi ro'yxatda avval muhimlari; bo'limlarda — kun bo'yicha, bir kun ichida muhimi oldinda.
        order = {'done': 'done_at IS NULL, done_at DESC, id DESC',
                 'today': 'COALESCE(priority,2), day, id'}.get(view, 'day IS NULL, day, COALESCE(priority,2), id')
        return self.db.execute('SELECT * FROM tasks WHERE ' + ' AND '.join(clauses)
            + ' ORDER BY ' + order + ' LIMIT 9 OFFSET ?', args + [offset]).fetchall()

    def tasks(self, owner, archive=-1):
        """Hamma ochiq ishlar va arxivning eng yangi `archive` tasi (-1 — hammasi)."""
        return (self.db.execute('SELECT * FROM tasks WHERE owner=? AND done=0 ORDER BY day IS NULL, day, id', (owner,)).fetchall()
                + self.db.execute('''SELECT * FROM tasks WHERE owner=? AND done=1
                    ORDER BY done_at IS NULL, done_at DESC, id DESC LIMIT ?''', (owner, archive)).fetchall())

    def edit(self, owner, task_id, category, title, day, reminder, repeat=None):
        row = self.task(owner, task_id)
        old = row['title'] if row else None
        with self.db:
            # Eslatma vaqti o'zgarsa, u qayta yuboriladi.
            self.db.execute('''UPDATE tasks SET category=?, title=?, day=?, reminder=?, repeat=?,
                since=CASE WHEN ? IS NULL THEN NULL ELSE COALESCE(since, ?) END,
                reminded=CASE WHEN reminder IS ? THEN reminded ELSE 0 END WHERE owner=? AND id=?''',
                (category, title, day, reminder, repeat, repeat, now().date().isoformat(), reminder, owner, task_id))
            # Nomi o'zgarsa va muhimlikni foydalanuvchi o'zi tanlamagan bo'lsa — qayta baholanadi.
            self.db.execute('''UPDATE tasks SET priority=?, prio_by='rule'
                WHERE owner=? AND id=? AND COALESCE(prio_by,'rule')!='user' AND title IS NOT ?''',
                (priority.guess(title), owner, task_id, old))

    def set_priority(self, owner, task_id, prio, by, only_from=None):
        """by='user' — foydalanuvchi tanladi; by='rule' — «Avto»ga qaytarildi, AI qayta baholaydi."""
        if by == 'rule':
            row = self.task(owner, task_id)
            prio = priority.guess(row['title']) if row else 2
        with self.db:
            self.db.execute('UPDATE tasks SET priority=?, prio_by=? WHERE owner=? AND id=?'
                            + (' AND prio_by IS ?' if only_from else ''),
                            (prio, by, owner, task_id) + ((only_from,) if only_from else ()))

    def unrated(self, limit=25, owner=None):
        """AI hali baholamagan ochiq bir martalik ishlar (doimiy ishlar o'z bo'limida turadi)."""
        return self.db.execute('''SELECT * FROM tasks WHERE done=0 AND repeat IS NULL AND prio_by='rule'
            AND owner=COALESCE(?,owner) ORDER BY id DESC LIMIT ?''', (owner, limit)).fetchall()

    def delete(self, owner, task_id):
        """Vazifa savatga o'tadi. Savatdagi raqamini qaytaradi — shu bilan tiklanadi."""
        row = self.task(owner, task_id)
        if not row:
            return None
        with self.db:
            # Eng katta raqamli yozuv qoladi: NEXT_ID shunga tayanadi.
            self.db.execute('DELETE FROM trash WHERE deleted<? AND task<(SELECT MAX(task) FROM trash)',
                            ((now() - timedelta(days=30)).isoformat(),))
            cur = self.db.execute('INSERT INTO trash (owner, deleted, task, data) VALUES (?,?,?,?)',
                                  (owner, now().isoformat(), row['id'], json.dumps(dict(row))))
            self.db.execute('DELETE FROM tasks WHERE owner=? AND id=?', (owner, task_id))
        return cur.lastrowid

    def restore(self, owner, trash_id):
        """Savatdagi vazifani eski raqami bilan tiklaydi (doimiy ish tarixi ham shu raqamga bog'langan)."""
        saved = self.db.execute('SELECT data FROM trash WHERE owner=? AND id=?', (owner, trash_id)).fetchone()
        if not saved:
            return False
        data = json.loads(saved[0])
        if self.db.execute('SELECT 1 FROM tasks WHERE id=?', (data['id'],)).fetchone():
            del data['id']  # Raqam band bo'lib qolgan — yangisi beriladi.
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO tasks (%s) VALUES (%s)' % (','.join(data), ','.join('?' * len(data))),
                            list(data.values()))
            self.db.execute('DELETE FROM trash WHERE id=?', (trash_id,))
        return True

    def has_steps(self, owner, task_id):
        """Bu ish qadamlarga bo'lingan va ulardan ochiqlari bor."""
        return bool(self.db.execute('SELECT 1 FROM tasks WHERE owner=? AND done=0 AND source LIKE ?',
                                    (owner, 'split:%d:%%' % task_id)).fetchone())

    def add_steps(self, owner, row, steps):
        token = secrets.token_hex(4)
        for i, step in enumerate(steps):
            self.add(owner, row['category'], step, row['day'], None, 'split:%d:%s:%d' % (row['id'], token, i),
                     None, row['priority'], 'ai')

    def complete(self, owner, task_id, done):
        row = self.task(owner, task_id)
        if not row:
            return
        today = now().date()
        if done and row['repeat'] and not row['done']:
            # Doimiy vazifa: shu kungi nusxasi arxivga tushadi, o'zi keyingi kunga o'tadi.
            # Kelajakdagi kunni oldindan bajarib bo'lmaydi — ikki marta bosilsa ham bir marta sanaladi.
            if not row['day'] or row['day'] > today.isoformat():
                return
            base = date.fromisoformat(row['day'])
            nxt = next_occurrence(row['repeat'], base, max(base, today) + timedelta(days=1)).isoformat()
            with self.db:
                self.db.execute('''INSERT OR IGNORE INTO tasks (id,owner,category,title,day,done,done_at,source)
                    VALUES (''' + NEXT_ID + ''',?,?,?,?,1,?,?)''', (owner, row['category'], row['title'], row['day'],
                                               now().isoformat(), 'rep:%s:%s' % (task_id, row['day'])))
                self.db.execute('UPDATE tasks SET day=?, reminder=?, reminded=0, snooze=NULL WHERE id=?',
                                (nxt, at_day(nxt, row['reminder']), task_id))
            return
        if not done and row['source'].startswith('rep:'):
            # Doimiy vazifaning arxivdagi nusxasi qayta ochilsa: nusxa o'chadi, vazifa o'sha kunga qaytadi.
            parent_id, day = row['source'].split(':')[1:3]
            parent = self.task(owner, int(parent_id))
            with self.db:
                self.db.execute('DELETE FROM tasks WHERE id=?', (task_id,))
                if parent and parent['day'] and parent['day'] > day:
                    # Eslatma bosqichlari o'tgan deb belgilanadi: qayta ochilgan ish ertalabki ro'yxatda turadi.
                    self.db.execute('UPDATE tasks SET day=?, reminder=?, reminded=3 WHERE id=?',
                                    (day, at_day(day, parent['reminder']), parent['id']))
            return
        with self.db:
            # Qayta bosilsa vaqt o'zgarmaydi: arxivda ish o'zi bajarilgan kunda qoladi.
            self.db.execute('''UPDATE tasks SET done_at=CASE WHEN ? THEN COALESCE(done_at, ?) END, done=?
                WHERE owner=? AND id=?''', (int(done), now().isoformat(), int(done), owner, task_id))

    def tomorrow(self, owner, task_id, day):
        row = self.task(owner, task_id)
        if not row:
            return
        with self.db:
            # Soat saqlanadi: ertaga o'sha vaqtda yana eslatiladi.
            # «Har hafta» hafta kuniga aylantiriladi: bir marta surilgani jadvalni boshqa kunga ko'chirib yubormasin.
            repeat = 'w:%d' % date.fromisoformat(row['day']).weekday() if row['repeat'] == 'weekly' and row['day'] else row['repeat']
            self.db.execute('UPDATE tasks SET day=?, reminder=?, repeat=?, reminded=0, snooze=NULL WHERE owner=? AND id=?',
                            (day, at_day(day, row['reminder']), repeat, owner, task_id))

    def roll_repeating(self, today, owner=None):
        """O'tkazib yuborilgan doimiy vazifalar to'planib qolmaydi: bugungi navbatiga o'tadi."""
        rows = self.db.execute('''SELECT * FROM tasks WHERE done=0 AND repeat IS NOT NULL
            AND day IS NOT NULL AND day<? AND owner=COALESCE(?,owner)''', (today.isoformat(), owner)).fetchall()
        for row in rows:
            day = next_occurrence(row['repeat'], date.fromisoformat(row['day']), today).isoformat()
            with self.db:
                self.db.execute('UPDATE tasks SET day=?, reminder=?, reminded=0 WHERE id=?',
                                (day, at_day(day, row['reminder']), row['id']))

    # Eslatma bosqichlari: 1 — vaqtida, 2 — 2 soatdan keyin, 3 — yana 4 soatdan keyin.
    # Undan keyin bajarilmagan ish har kuni ertalabki ro'yxatda turadi.
    STAGE_HOURS = (0, 2, 6)

    def reminders(self, instant, owner=None):
        return self.db.execute('''SELECT * FROM tasks WHERE done=0 AND reminder IS NOT NULL AND reminded<3
            AND reminder<=? AND owner=COALESCE(?,owner) ORDER BY reminder LIMIT 200''', (instant.isoformat(), owner)).fetchall()

    def due_stage(self, row, instant):
        """Hozir qaysi bosqich navbatda; bot uzoq o'chiq bo'lsa, eskirgan bosqichlar o'tkazib yuboriladi."""
        stage = sum(1 for hours in self.STAGE_HOURS
                    if row['reminder'] <= (instant - timedelta(hours=hours)).isoformat())
        return stage if stage > row['reminded'] else 0

    def snooze(self, owner, task_id, until):
        with self.db:
            self.db.execute('UPDATE tasks SET snooze=? WHERE owner=? AND id=? AND done=0', (until, owner, task_id))

    def snoozed(self, instant, owner=None):
        """Kechiktirilgan eslatmalardan vaqti kelganlari."""
        return self.db.execute('''SELECT * FROM tasks WHERE done=0 AND snooze IS NOT NULL AND snooze<=?
            AND owner=COALESCE(?,owner)''', (instant.isoformat(), owner)).fetchall()

    def mark_reminded(self, task_id, stage=None):
        with self.db:
            if stage is None:
                self.db.execute('UPDATE tasks SET reminded=reminded+1 WHERE id=?', (task_id,))
            else:
                self.db.execute('UPDATE tasks SET reminded=? WHERE id=?', (stage, task_id))

    def done_on(self, owner, day):
        return self.db.execute('''SELECT * FROM tasks WHERE owner=? AND done=1 AND substr(done_at,1,10)=?
            ORDER BY done_at''', (owner, day)).fetchall()

    def postpone_open(self, owner, today):
        """Kechki «Qolganini ertaga»: bugungi va muddati o'tgan ochiq ishlar ertangi kunga o'tadi."""
        tomorrow = today + timedelta(days=1)
        rows = self.due_today(owner, today.isoformat())
        for row in rows:
            # Doimiy ish o'z jadvalidan chiqmaydi: haftalik bo'lsa, keyingi haftaning o'sha kuniga o'tadi.
            day = (next_occurrence(row['repeat'], date.fromisoformat(row['day']), tomorrow) if row['repeat']
                   else tomorrow).isoformat()
            with self.db:
                self.db.execute('UPDATE tasks SET day=?, reminder=?, reminded=0 WHERE id=?',
                                (day, at_day(day, row['reminder']), row['id']))
        return len(rows)

    def due_today(self, owner, today):
        """Ertalabki ro'yxat: bugungi va muddati o'tgan ochiq ishlar (vaqti bo'lmasa ham)."""
        return self.db.execute('''SELECT * FROM tasks WHERE owner=? AND done=0 AND day IS NOT NULL AND day<=?
            ORDER BY day, reminder IS NULL, reminder, id''', (owner, today)).fetchall()

    def save_day(self, owner, day, done, missed):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO days VALUES (?,?,?,?)', (owner, day, done, missed))

    def missed_by_day(self, owner, since):
        return dict(self.db.execute('SELECT day, missed FROM days WHERE owner=? AND day>=?', (owner, since)).fetchall())

    def done_counts(self, owner, since):
        """Kun va bo'lim kesimida bajarilgan ishlar soni (done_at mahalliy vaqtda saqlanadi)."""
        return self.db.execute('''SELECT substr(done_at,1,10) AS d, category, COUNT(*) FROM tasks
            WHERE owner=? AND done=1 AND done_at IS NOT NULL AND substr(done_at,1,10)>=? GROUP BY d, category''',
            (owner, since)).fetchall()

    def done_total(self, owner):
        return self.db.execute('SELECT COUNT(*) FROM tasks WHERE owner=? AND done=1', (owner,)).fetchone()[0]

    def habits(self, owner):
        return self.db.execute('''SELECT * FROM tasks WHERE owner=? AND done=0 AND repeat IS NOT NULL
            ORDER BY reminder IS NULL, substr(reminder,12), id''', (owner,)).fetchall()

    def habit_log(self, owner, task_id):
        """Doimiy ishning bajarilgan kunlari: {navbatdagi kun: arxivdagi nusxa id}."""
        rows = self.db.execute('''SELECT id, day FROM tasks WHERE owner=? AND done=1 AND source LIKE ?''',
                               (owner, 'rep:%d:%%' % task_id)).fetchall()
        return {r['day']: r['id'] for r in rows if r['day']}

    def complete_on(self, owner, task_id, day):
        """Doimiy ishni aniq bir kun uchun bajarilgan deb belgilaydi (masalan, kechagi qadamlar yarim tunda kelsa)."""
        row = self.task(owner, task_id)
        if not row or not row['repeat'] or row['done']:
            return False
        if row['day'] == day:
            self.complete(owner, task_id, True)
            return True
        with self.db:
            cur = self.db.execute('''INSERT OR IGNORE INTO tasks (id,owner,category,title,day,done,done_at,source)
                VALUES (''' + NEXT_ID + ''',?,?,?,?,1,?,?)''', (owner, row['category'], row['title'], day, now().isoformat(),
                                            'rep:%s:%s' % (task_id, day)))
        return cur.rowcount > 0

    def add_done(self, owner, category, title, day, source):
        """Bajarilgan ish sifatida darhol arxivga tushadi (masalan, qadam maqsadi). Takror qo'shilmaydi."""
        stamp = now()
        if day < stamp.date().isoformat():
            stamp = datetime.fromisoformat(day + 'T23:59').replace(tzinfo=TZ)
        with self.db:
            cur = self.db.execute('''INSERT OR IGNORE INTO tasks (id,owner,category,title,day,done,done_at,source)
                VALUES (''' + NEXT_ID + ''',?,?,?,?,1,?,?)''', (owner, category, title, day, stamp.isoformat(), source))
        return cur.rowcount > 0

    def save_steps(self, owner, day, count, kcal=None, km=None):
        """Kun davomida qiymatlar faqat ko'payadi: kechikkan yoki takroriy yuborish kamaytirib yubormasin."""
        with self.db:
            self.db.execute('''INSERT INTO steps (owner, day, count, updated, kcal, km) VALUES (?,?,?,?,?,?)
                ON CONFLICT(owner, day) DO UPDATE SET count=MAX(count, excluded.count), updated=excluded.updated,
                kcal=CASE WHEN excluded.kcal IS NULL THEN kcal ELSE MAX(COALESCE(kcal, 0), excluded.kcal) END,
                km=CASE WHEN excluded.km IS NULL THEN km ELSE MAX(COALESCE(km, 0), excluded.km) END''',
                (owner, day, count, now().isoformat(), kcal, km))
        return self.db.execute('SELECT count FROM steps WHERE owner=? AND day=?', (owner, day)).fetchone()[0]

    def steps_since(self, owner, since):
        return dict(self.db.execute('SELECT day, count FROM steps WHERE owner=? AND day>=?', (owner, since)).fetchall())

    def activity_since(self, owner, since):
        """{kun: (qadam, kaloriya yoki None, km yoki None)}"""
        rows = self.db.execute('SELECT day, count, kcal, km FROM steps WHERE owner=? AND day>=?', (owner, since))
        return {r[0]: (r[1], r[2], r[3]) for r in rows}

    def last_steps_sync(self, owner):
        row = self.db.execute('SELECT MAX(updated) FROM steps WHERE owner=?', (owner,)).fetchone()
        return row[0] if row else None

    def open_tasks(self, owner):
        return self.db.execute('SELECT * FROM tasks WHERE owner=? AND done=0', (owner,)).fetchall()

    @staticmethod
    def _hash(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def new_login(self, owner, minutes=10):
        code = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute('DELETE FROM logins WHERE expires<?', (now().isoformat(),))
            self.db.execute('DELETE FROM sessions WHERE expires<?', (now().isoformat(),))
            self.db.execute('INSERT INTO logins VALUES (?,?,?)',
                            (self._hash(code), owner, (now() + timedelta(minutes=minutes)).isoformat()))
        return code

    def use_login(self, code, days=180):
        """Havola bir marta ishlaydi: muvaffaqiyatli bo'lsa yangi seans tokenini qaytaradi."""
        with self.db:
            row = self.db.execute('SELECT owner FROM logins WHERE code=? AND expires>=?',
                                  (self._hash(code), now().isoformat())).fetchone()
            self.db.execute('DELETE FROM logins WHERE code=?', (self._hash(code),))
            if not row:
                return None
            token = secrets.token_urlsafe(32)
            self.db.execute('INSERT INTO sessions VALUES (?,?,?)',
                            (self._hash(token), row[0], (now() + timedelta(days=days)).isoformat()))
        return token

    def session_owner(self, token):
        row = self.db.execute('SELECT owner FROM sessions WHERE token=? AND expires>=?',
                              (self._hash(token), now().isoformat())).fetchone()
        return row[0] if row else None

    def end_session(self, token):
        with self.db:
            self.db.execute('DELETE FROM sessions WHERE token=?', (self._hash(token),))

    def add_push(self, owner, endpoint, data):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO push_subs VALUES (?,?,?)', (endpoint, owner, data))

    def push_subs(self, owner):
        return self.db.execute('SELECT * FROM push_subs WHERE owner=?', (owner,)).fetchall()

    def delete_push(self, endpoint, owner=None):
        with self.db:
            if owner is None:
                self.db.execute('DELETE FROM push_subs WHERE endpoint=?', (endpoint,))
            else:
                self.db.execute('DELETE FROM push_subs WHERE endpoint=? AND owner=?', (endpoint, owner))
