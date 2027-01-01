"""Namuna: ilovani Telegram, token va internetsiz sinab ko'rish.

    python3 demo.py

Vaqtinchalik bazani o'ylab topilgan vazifalar bilan to'ldiradi va bir martalik kirish havolasini chiqaradi.
Dastur to'xtaganda baza o'chadi; haqiqiy `data/` papkasiga tegilmaydi.
"""
import random
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import content
import web
from storage import TZ, Store, at_day, next_occurrence, now

OWNER, PORT = 1, 8799
HABITS = (('personal', 'Sport — 30 daqiqa', '07:00', 'daily'), ('career', 'Ingliz tili', None, 'w:024'),
          ('personal', 'Kitob o‘qish', None, 'alt'))
TASKS = (('work', 'Haftalik hisobot', 0, None), ('personal', 'Shifokorga yozilish', 0, None),
         ('family', 'Kommunal to‘lovni qilish', 0, None), ('family', 'Onamga qo‘ng‘iroq qilish', 0, None),
         ('personal', 'Yangi film ko‘rish', 0, None), ('work', 'Taqdimotni tayyorlash', 1, None),
         ('career', 'Portfolio saytini yangilash', 3, None), ('family', 'Ijara to‘lovi', 5, 'm:5'))

BRANDS = (('Instagram', '📸', 'pink', 12, 9), ('YouTube', '▶️', 'red', 4, 3), ('Podkast', '🎙', 'violet', 8, 4), ('Do‘kon', '🛍', 'teal', 15, 13))
IDEAS = ((0, 'Kuniga 10 daqiqada til o‘rganish', '3 ta oddiy qoida va o‘z tajribam', 0, 'shot', 'https://docs.google.com/document/d/namuna'),
         (1, 'Bir oy telefonsiz: nima o‘zgardi?', 'Boshida raqam bilan ilgak: kuniga 5 soat', 2, 'script', None),
         (0, 'Ertalabki tartibim', '', None, 'script', None), (2, 'Mehmon: yosh tadbirkor', '5 ta savol tayyorlash', None, 'script', None),
         (3, 'Yangi kolleksiya sharhi', 'Oldin va keyin formatida', 1, 'shot', None),
         (0, 'Telefonda suratga olishning 5 siri', '', -1, 'script', None), (0, 'Kitobdan 3 ta fikr', '', None, 'script', None),
         (2, 'Birinchi ishim haqida', 'Xatolar va saboqlar', None, 'script', None), (3, 'Mijoz savollari', '', 0, 'script', None))


def on(day):
    """Vaqtni o'sha kunning ertalabiga qo'yadi: odatlar tarixi shunday to'ldiriladi."""
    return mock.patch('storage.now', return_value=datetime.fromisoformat(day.isoformat() + 'T09:00').replace(tzinfo=TZ))


def fill(store):
    store.set('owner', OWNER)
    today = now().date()
    start = today - timedelta(days=45)
    with on(start):
        ids = [store.add(OWNER, category, title, start.isoformat(),
                         at_day(start.isoformat(), '0000-00-00T' + clock) if clock else None, 'habit%d' % i, repeat)
               for i, (category, title, clock, repeat) in enumerate(HABITS)]
    random.seed(7)
    for n in range(45):
        day = start + timedelta(days=n)
        with on(day):
            store.roll_repeating(day)
            for task_id in ids:
                # Boshida ko'proq qoldiriladi, keyin odat mustahkamlanadi.
                if store.task(OWNER, task_id)['day'] == day.isoformat() and random.random() < 0.45 + 0.5 * n / 45:
                    store.complete(OWNER, task_id, True)
    store.roll_repeating(today)
    for i, (category, title, days, repeat) in enumerate(TASKS):
        day = next_occurrence(repeat, today, today) if repeat else today + timedelta(days=days)
        store.add(OWNER, category, title, day.isoformat(), None, 'task%d' % i, repeat)

    if not content.enabled():
        return
    # O'tgan oy boshidan beri yuritilayotgan kontent reja; ba'zi bo'limlar jadvaldan biroz ortda.
    ids = []
    for name, emoji, color, goal, posted in BRANDS:
        ids.append(content.add_brand(store, OWNER, {'name': name, 'emoji': emoji, 'color': color, 'goal': goal}))
        for n in range(posted):
            day = today.replace(day=max(1, today.day * (n + 1) // (posted + 1)))
            content.add(store, OWNER, {'title': '%s — %d-son' % (name, n + 1), 'brand': ids[-1], 'status': 'posted',
                                       'posted': day.isoformat()}, 'demo%d:%d' % (ids[-1], n))
    with store.db:
        store.db.execute('UPDATE brands SET since=?', (start.isoformat(),))
    for i, (brand, title, note, days, status, link) in enumerate(IDEAS):
        content.add(store, OWNER, {'title': title, 'brand': ids[brand], 'note': note, 'status': status, 'link': link,
                                   'day': None if days is None else (today + timedelta(days=days)).isoformat()}, 'idea%d' % i)


def main():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'demo.sqlite3'
        store = Store(path)
        fill(store)
        web.serve(path, lambda init_data: None, '127.0.0.1', PORT)
        print('Brauzerda oching (Chrome yoki Firefox), havola bir marta ishlaydi:\n'
              'http://127.0.0.1:%d/login?code=%s\nTo‘xtatish: Ctrl+C' % (PORT, store.new_login(OWNER)), flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print()


if __name__ == '__main__':
    main()
