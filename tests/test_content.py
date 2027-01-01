import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import test_web

import ai
import backup
import content
import insights
from bot import CATEGORIES, Bot
from storage import TZ, Store

OWNER = 123


def at(stamp):
    """Hamma modul uchun bitta «hozir»."""
    instant = datetime.fromisoformat(stamp).replace(tzinfo=TZ)
    patches = [mock.patch(name + '.now', return_value=instant) for name in ('storage', 'content', 'insights', 'bot')]

    class Clock:
        def __enter__(self):
            [p.start() for p in patches]

        def __exit__(self, *args):
            [p.stop() for p in patches]
    return Clock()


class FakeApi:
    def __init__(self):
        self.sent = []

    def call(self, method, **params):
        self.sent.append((method, params))
        return {'message_id': 1}


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 't.sqlite3')
        self.store.set('owner', OWNER)
        self.n = 0

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def brand(self, goal=12, name='Blog', since='2026-01-01'):
        brand_id = content.add_brand(self.store, OWNER, {'name': name, 'emoji': '📸', 'color': 'pink', 'goal': goal})
        with self.store.db:
            self.store.db.execute('UPDATE brands SET since=? WHERE id=?', (since, brand_id))
        return brand_id

    def item(self, brand, **extra):
        self.n += 1
        return content.add(self.store, OWNER, dict({'title': 'K%d' % self.n, 'brand': brand}, **extra), 's%d' % self.n)

    def test_pace_counts_only_finished_days_and_starts_when_brand_was_added(self):
        self.brand(goal=30)
        late = self.brand(goal=30, name='Yangi', since='2026-06-20')
        first = content.pace(self.store, OWNER, date(2026, 6, 1))
        self.assertEqual((first['expected'], first['pct']), (0, None))  # Oyning birinchi kuni jarimasiz.
        mid = content.pace(self.store, OWNER, date(2026, 6, 21))
        self.assertEqual([b['expected'] for b in mid['brands']], [20, 1])
        self.assertEqual(mid['brands'][1]['id'], late)

    def test_extra_posts_in_one_brand_do_not_cover_another(self):
        with at('2026-06-16T10:00'):
            a, b = self.brand(goal=10), self.brand(goal=10, name='Ikkinchi')
            for _ in range(10):
                self.item(a, status='posted')
            p = content.pace(self.store, OWNER)
        self.assertEqual((p['expected'], p['pct'], p['behind']), (10, 50, 5))
        self.assertEqual([x['behind'] for x in p['brands']], [0, 5])
        self.assertEqual(b, p['brands'][1]['id'])

    def test_score_mixes_content_and_is_unchanged_without_brands(self):
        with at('2026-06-16T10:00'):
            for i in range(7):
                self.store.add_done(OWNER, 'work', 'ish', '2026-06-%02d' % (10 + i), 'd%d' % i)
            before = insights.report(self.store, OWNER, CATEGORIES)
            self.assertEqual((before['score'], before['content']), (100, None))
            self.brand(goal=30)
            after = insights.report(self.store, OWNER, CATEGORIES)
            self.assertEqual((after['work'], after['content'], after['score']), (100, 0, 60))
            self.assertTrue(any('ortda' in tip for tip in after['tips']))

    def test_posted_content_keeps_the_streak(self):
        with at('2026-06-16T10:00'):
            brand = self.brand()
            for day in ('2026-06-14', '2026-06-15', '2026-06-16'):
                self.item(brand, status='posted', posted=day)
            r = insights.report(self.store, OWNER, CATEGORIES)
        self.assertEqual((r['streak'], r['done7'], r['total']), (3, 3, 3))

    def test_links(self):
        self.assertEqual(content.parse_link('docs.google.com/d/1'), 'https://docs.google.com/d/1')
        self.assertEqual(content.parse_link('  https://a.uz/x?y=1 '), 'https://a.uz/x?y=1')
        self.assertIsNone(content.parse_link(''))
        for bad in ('javascript:alert(1)', 'data:text/html,x', 'salom', 'https://a b.uz', 'file:///etc'):
            with self.assertRaises(content.Invalid, msg=bad):
                content.parse_link(bad)

    def test_posting_twice_keeps_time_and_future_date_is_refused(self):
        with at('2026-06-16T10:00'):
            brand = self.brand()
            item = self.item(brand, day='2026-06-20')
            content.set_stage(self.store, OWNER, content.get(self.store, OWNER, item), 'posted')
        with at('2026-06-17T10:00'):
            content.set_stage(self.store, OWNER, content.get(self.store, OWNER, item), 'posted')
            row = content.get(self.store, OWNER, item)
            self.assertEqual((row['posted_at'][:10], row['day']), ('2026-06-16', '2026-06-20'))
            with self.assertRaises(content.Invalid):
                self.item(brand, status='posted', posted='2026-06-18')

    def test_old_stages_become_script(self):
        with at('2026-06-16T10:00'):
            brand = self.brand()
            old, ready, posted = self.item(brand), self.item(brand), self.item(brand, status='posted')
        with self.store.db:
            self.store.db.execute("UPDATE contents SET status='idea' WHERE id=?", (old,))
            self.store.db.execute("UPDATE contents SET status='ready' WHERE id=?", (ready,))
        again = Store(Path(self.temp.name) / 't.sqlite3')
        self.assertEqual([content.get(again, OWNER, i)['status'] for i in (old, ready, posted)], ['script', 'script', 'posted'])
        again.db.close()

    def test_ai_text_hides_internal_ids(self):
        self.assertEqual(ai.no_ids('Hisobotni (id: 154) bajaring, keyin (id=3, 4) ni.'), 'Hisobotni bajaring, keyin ni.')
        self.assertEqual(ai.no_ids('Ideal kun (2 ta ish)'), 'Ideal kun (2 ta ish)')

    def test_backup_carries_content(self):
        with at('2026-06-16T10:00'):
            self.item(self.brand(), body='matn')
        raw = backup.export(self.store, OWNER)
        other = Store(Path(self.temp.name) / 'o.sqlite3')
        backup.restore(other, raw)
        self.assertEqual(content.open_items(other, OWNER)[0]['body'], 'matn')
        other.db.close()

    def bot(self):
        api = FakeApi()
        return Bot(api, self.store, 'https://x.uz'), api

    def test_noon_nudge_once_only_when_needed(self):
        bot, api = self.bot()
        with at('2026-06-16T12:01'):
            brand = self.brand(goal=1)
            self.item(brand, status='posted')
            bot.content_nudge(OWNER, content.now())
            self.assertEqual(api.sent, [])  # Jadvalda: bezovta qilinmaydi.
            self.store.set('content_day', '')
            item = self.item(brand, day='2026-06-16')
            bot.content_nudge(OWNER, content.now())
            bot.content_nudge(OWNER, content.now())
        self.assertEqual(len(api.sent), 1)
        self.assertIn('cshot:%d' % item, json.dumps(api.sent[0][1]))
        with at('2026-06-16T12:05'):
            # Bosqichma-bosqich: bitta bosishda «chiqdi» bo'lib ketmaydi.
            self.assertIn('Syomka', bot.callback(OWNER, 'cshot:%d' % item))
            self.assertIn('allaqachon', bot.callback(OWNER, 'cshot:%d' % item))
            self.assertEqual(content.get(self.store, OWNER, item)['status'], 'shot')
            self.assertIn('cdone:%d' % item, json.dumps(bot.content_buttons(OWNER, content.now().date())))
            self.assertIn('2/1', bot.callback(OWNER, 'cdone:%d' % item))
            self.assertIn('allaqachon', bot.callback(OWNER, 'cdone:%d' % item))

    def test_nudge_can_be_off_and_does_not_come_late(self):
        bot, api = self.bot()
        self.brand(goal=30)
        with at('2026-06-16T20:30'):
            bot.content_nudge(OWNER, content.now())
        self.store.set('content_hour', 'off')
        with at('2026-06-16T13:00'):
            bot.content_nudge(OWNER, content.now())
        self.assertEqual(api.sent, [])

    def test_morning_and_evening_mention_content_even_without_tasks(self):
        bot, api = self.bot()
        self.brand(goal=30)
        with mock.patch('ai.available', return_value=False):
            with at('2026-06-16T08:00'):
                bot.morning(OWNER, content.now())
            with at('2026-06-16T21:00'):
                bot.evening(OWNER, content.now())
        self.assertEqual(len(api.sent), 2)
        for _, params in api.sent:
            self.assertIn('Jadvaldan ortda: 📸 Blog — 15 ta', params['text'])

    def test_command_text(self):
        bot, api = self.bot()
        with at('2026-06-16T10:00'):
            bot.message(OWNER, '/kontent')
            self.brand()
            bot.message(OWNER, '🎬 Kontent')
        self.assertIn('Hali bo‘lim yo‘q', api.sent[0][1]['text'])
        self.assertIn('0/12', api.sent[1][1]['text'])


class ApiTests(unittest.TestCase):
    setUp, tearDown, call = test_web.WebTests.setUp, test_web.WebTests.tearDown, test_web.WebTests.call

    def ok(self, path, body=None):
        status, data = self.call(path, body)
        self.assertEqual(status, 200, data)
        return data

    def test_full_life_of_a_content(self):
        brand = self.ok('/api/brands', {'name': 'Blog', 'emoji': '📸', 'color': 'pink', 'goal': 12})['added']
        body = {'title': 'Salom', 'brand': brand, 'note': 'g‘oya', 'body': 'm' * 15000, 'link': 'docs.google.com/x', 'key': 'k1'}
        first, again = self.ok('/api/content', body)['added'], self.ok('/api/content', body)
        self.assertEqual((again['added'], len(again['content']['items'])), (first, 1))
        item = again['content']['items'][0]
        self.assertEqual((item['text'], item['link'], 'body' in item), (True, 'https://docs.google.com/x', False))
        path = '/api/content/%d' % first
        self.assertEqual(self.ok(path), {'body': 'm' * 15000})
        # Matn yuborilmasa, saqlangani o'chib ketmaydi.
        self.ok(path, {'action': 'edit', 'title': 'Yangi', 'brand': brand, 'status': 'shot'})
        self.assertEqual(len(self.ok(path)['body']), 15000)
        self.assertEqual(self.ok(path, {'action': 'move', 'to': 'posted'})['content']['posted'], 1)
        back = self.ok(path, {'action': 'move', 'to': 'shot'})['content']
        self.assertEqual((back['posted'], back['items'][0]['status'], back['items'][0]['posted']), (0, 'shot', None))
        self.assertEqual(self.call(path, {'action': 'move', 'to': 'zz'})[0], 400)
        self.assertEqual(self.call(path, {'action': 'move'})[0], 400)
        self.assertEqual(self.ok(path, {'action': 'delete'})['content']['items'], [])
        self.assertEqual(len(self.ok(path, {'action': 'restore'})['content']['items']), 1)
        self.assertEqual(self.ok('/api/brands/%d' % brand, {'action': 'delete'})['content']['items'], [])
        self.assertEqual(self.call(path)[0], 400)
        self.assertEqual(len(self.ok('/api/brands/%d' % brand, {'action': 'restore'})['content']['items']), 1)

    def test_bad_input_and_strangers(self):
        for data in ({'name': '', 'goal': 5}, {'name': 'A', 'goal': 0}, {'name': 'A', 'goal': 91}, {'name': 'A', 'goal': 'x'}):
            self.assertEqual(self.call('/api/brands', data)[0], 400, data)
        brand = self.ok('/api/brands', {'name': 'A', 'goal': 3, 'color': 'url(x)'})
        self.assertEqual(brand['content']['brands'][0]['color'], 'pink')
        good = {'title': 'x', 'brand': brand['added']}
        for extra in ({'title': ' '}, {'brand': 99}, {'brand': None}, {'link': 'javascript:1'}, {'status': 'zz'}, {'day': '2026-13-01'},
                      {'body': 'x' * 20001}, {'note': 'x' * 3001}):
            self.assertEqual(self.call('/api/content', dict(good, **extra))[0], 400, extra)
        item = self.ok('/api/content', good)['added']
        self.assertEqual(self.call('/api/content/%d' % item, user=5)[0], 403)
        self.assertEqual(self.call('/api/content', good, user=5)[0], 403)


if __name__ == '__main__':
    unittest.main()
