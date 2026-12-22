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

import web
from storage import TZ, Store, at_day, next_occurrence, now

OWNER, PORT = 1, 8799
HABITS = (('personal', 'Sport — 30 daqiqa', '07:00', 'daily'), ('career', 'Ingliz tili', None, 'w:024'),
          ('personal', 'Kitob o‘qish', None, 'alt'))
TASKS = (('work', 'Haftalik hisobot', 0, None), ('personal', 'Shifokorga yozilish', 0, None),
         ('family', 'Kommunal to‘lovni qilish', 0, None), ('family', 'Onamga qo‘ng‘iroq qilish', 0, None),
         ('personal', 'Yangi film ko‘rish', 0, None), ('work', 'Taqdimotni tayyorlash', 1, None),
         ('career', 'Portfolio saytini yangilash', 3, None), ('family', 'Ijara to‘lovi', 5, 'm:5'))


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
