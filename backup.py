"""Zaxira: har kuni bazaning nusxasi serverda (oxirgi 7 kun), /zaxira buyrug'i bilan esa JSON fayl Telegramga.

JSON ichida faqat vazifalar, kun yakunlari, qadamlar va kontent reja bor — kalitlar va seanslar kirmaydi.
Tiklash (bot to'xtatilgan holda): python3 backup.py rejam-zaxira.json
"""
import json
import sqlite3
import sys
from pathlib import Path

KEEP = 7
TABLES = ('tasks', 'days', 'steps', 'brands', 'contents')


def daily(store, folder, day):
    """Bugungi nusxa hali olinmagan bo'lsa oladi va eskilarini o'chiradi."""
    folder = Path(folder)
    target = folder / ('rejam-%s.sqlite3' % day)
    if target.exists():
        return False
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    part = target.with_suffix('.part')
    part.unlink(missing_ok=True)
    copy = sqlite3.connect(str(part))
    try:
        store.db.backup(copy)
    finally:
        copy.close()
    part.rename(target)  # Yarim yozilgan nusxa hech qachon tayyor nusxa bo'lib ko'rinmaydi.
    for old in sorted(folder.glob('rejam-*.sqlite3'))[:-KEEP]:
        old.unlink()
    return True


def export(store, owner):
    data = {'app': 'rejam', 'version': 1}
    for table in TABLES:
        data[table] = [dict(row) for row in store.db.execute('SELECT * FROM %s WHERE owner=?' % table, (owner,))]
    return json.dumps(data, ensure_ascii=False, indent=1).encode()


def restore(store, raw, owner=None):
    """Faylda bor, bazada yo'q yozuvlarni qaytaradi; mavjudlariga tegmaydi. Qo'shilgan vazifalar sonini qaytaradi."""
    data = json.loads(raw)
    if data.get('app') != 'rejam':
        raise ValueError('Bu Rejam zaxirasi emas')
    before = store.db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]
    with store.db:
        for table in TABLES:
            known = {r[1] for r in store.db.execute('PRAGMA table_info(%s)' % table)}
            for row in data.get(table, []):
                row = {k: v for k, v in row.items() if k in known}
                if owner:
                    row['owner'] = int(owner)
                store.db.execute('INSERT OR IGNORE INTO %s (%s) VALUES (%s)' % (
                    table, ','.join(row), ','.join('?' * len(row))), list(row.values()))
    return store.db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0] - before


if __name__ == '__main__':
    from storage import Store
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = Path(__file__).resolve().parent / 'data' / 'rejam.sqlite3'
    base = Store(path)
    print('Tiklandi: %d ta vazifa' % restore(base, Path(sys.argv[1]).read_bytes(), base.get('owner')))
