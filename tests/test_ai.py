import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ai
import web
from bot import Bot
from storage import Store
from test_routine import Clock, FakeAPI, at
import test_web


class ParseTests(unittest.TestCase):
    """AI javobini tekshirish: noto'g'ri sana/vaqt tuzatiladi, kunduzi o'tgan soat ertaga o'tadi."""

    def parse(self, answer, instant='2026-12-09T14:00'):
        with mock.patch('ai.ask', return_value=answer):
            return ai.parse_task('x', at(instant))

    def test_valid_answer(self):
        r = self.parse({'category': 'personal', 'title': 'Sport', 'day': '2026-12-10', 'time': '18:00', 'repeat': '',
                        'priority': 'medium'})
        self.assertEqual(r, {'category': 'personal', 'title': 'Sport', 'day': '2026-12-10', 'time': '18:00', 'repeat': None,
                             'priority': 2})

    def test_past_time_today_moves_to_tomorrow(self):
        r = self.parse({'category': 'work', 'title': 'Qo‘ng‘iroq', 'day': '2026-12-09', 'time': '09:00', 'repeat': ''})
        self.assertEqual(r['day'], '2026-12-10')

    def test_bad_values_are_cleaned(self):
        r = self.parse({'category': 'work', 'title': 'Hisobot', 'day': 'ertaga', 'time': '25:99', 'repeat': ''})
        self.assertEqual((r['day'], r['time']), (None, None))
        self.assertIsNone(self.parse({'category': 'sport', 'title': 'x', 'day': '', 'time': '', 'repeat': ''}))
        self.assertIsNone(self.parse(None))

    def test_repeat_without_day_starts_today(self):
        r = self.parse({'category': 'personal', 'title': 'Kitob', 'day': '', 'time': '20:00', 'repeat': 'daily'})
        self.assertEqual((r['day'], r['repeat']), ('2026-12-09', 'daily'))

    def test_unavailable_without_key(self):
        with mock.patch.dict('os.environ', {}, clear=True):
            self.assertFalse(ai.available())
            self.assertIsNone(ai.ask('s', 'p', {}, 'low'))


class GeminiTests(unittest.TestCase):
    def test_falls_back_to_lite_model_and_skips_thoughts(self):
        import io, urllib.error
        seen = []

        def fake_post(model, body, timeout=60):
            seen.append(model)
            if len(seen) == 1:
                raise urllib.error.HTTPError('u', 429, 'busy', {}, io.BytesIO(b'quota'))
            return {'candidates': [{'content': {'parts': [{'text': 'hmm', 'thought': True}, {'text': '{"advice": "ok"}'}]}}]}
        with mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'k'}), mock.patch('ai.post', fake_post):
            self.assertEqual(ai.ask('s', 'p', ai.ADVICE_SCHEMA), {'advice': 'ok'})
        self.assertEqual(seen, list(ai.MODELS))

    def test_retries_when_both_models_busy(self):
        import io, urllib.error
        seen = []

        def fake_post(model, body, timeout=60):
            seen.append(model)
            if len(seen) <= 2:
                raise urllib.error.HTTPError('u', 503, 'busy', {}, io.BytesIO(b'high demand'))
            return {'candidates': [{'content': {'parts': [{'text': '{"advice": "ok"}'}]}}]}
        with mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'k'}), mock.patch('ai.post', fake_post), \
                mock.patch('ai.time.sleep') as sleep:
            self.assertEqual(ai.ask('s', 'p', ai.ADVICE_SCHEMA), {'advice': 'ok'})
        self.assertEqual(seen, list(ai.MODELS) + [ai.MODELS[0]])
        sleep.assert_called_once_with(ai.RETRY_WAIT)

    def test_bad_request_gives_none(self):
        import io, urllib.error

        def fake_post(model, body, timeout=60):
            raise urllib.error.HTTPError('u', 403, 'no', {}, io.BytesIO(b'key invalid'))
        with mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'k'}), mock.patch('ai.post', fake_post):
            self.assertIsNone(ai.ask('s', 'p', ai.ADVICE_SCHEMA))


class BotAITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 't.sqlite3')
        self.store.set('owner', 1)
        self.api = FakeAPI()
        self.bot = Bot(self.api, self.store)
        self.patch = mock.patch('ai.available', return_value=True)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.store.db.close()
        self.temp.cleanup()

    def say(self, text):
        self.bot.handle({'message': {'from': {'id': 1}, 'chat': {'id': 1, 'type': 'private'}, 'text': text}})

    def press(self, data):
        self.bot.handle({'callback_query': {'id': 'cb', 'from': {'id': 1}, 'data': data,
                                            'message': {'chat': {'id': 1, 'type': 'private'}}}})
        return [kw.get('text') for m, kw in self.api.calls if m == 'answerCallbackQuery'][-1]

    def test_free_text_becomes_task_in_one_step(self):
        parsed = {'category': 'personal', 'title': 'Sportga borish', 'day': '2026-12-10', 'time': '18:00', 'repeat': None}
        with Clock(at('2026-12-09T14:00')), mock.patch('ai.parse_task', return_value=parsed):
            self.say('ertaga 18:00 da sport')
        row = self.store.tasks(1)[0]
        self.assertEqual((row['category'], row['title'], row['day'], row['reminder'][11:16]),
                         ('personal', 'Sportga borish', '2026-12-10', '18:00'))
        text = self.api.sent()[-1]['text']
        self.assertIn('✨ Qo‘shildi', text)
        self.assertIn('Ertaga, 18:00', text)
        self.assertEqual(self.press('del:%d' % row['id']), 'Bekor qilindi 🗑')
        self.assertEqual(self.store.tasks(1), [])

    def test_falls_back_to_questions_when_ai_fails(self):
        with mock.patch('ai.parse_task', return_value=None):
            self.say('nimadir')
        self.assertIn('Qaysi bo‘limga', self.api.sent()[-1]['text'])
        self.assertEqual(self.store.tasks(1), [])

    def test_split_adds_steps_once(self):
        tid = self.store.add(1, 'career', 'Rezyumeni yangilash', '2026-12-10', None, 'r')
        with mock.patch('ai.split_task', return_value=['Eski rezyumeni ochish', 'Tajribani yozish']):
            self.assertEqual(self.press('split:%d' % tid), '✨ AI o‘ylayapti…')  # tugma darrov javob beradi
            self.press('split:%d' % tid)  # ikki marta bosilsa ham takrorlanmaydi
        titles = [r['title'] for r in self.store.tasks(1)]
        self.assertEqual(sorted(titles), ['Eski rezyumeni ochish', 'Rezyumeni yangilash', 'Tajribani yozish'])

    def test_morning_focus_and_evening_advice(self):
        self.store.add(1, 'work', 'Hisobot', '2026-12-09', None, 'a')
        b = self.store.add(1, 'family', 'Onamga qo‘ng‘iroq', '2026-12-07', None, 'b')
        self.store.set('closed_day', '2026-12-08')
        with Clock(at('2026-12-09T08:00')), mock.patch('ai.plan_day', return_value={'focus': [b], 'message': 'Onangizdan boshlang.'}):
            self.bot.remind()
        text = self.api.sent()[-1]['text']
        self.assertTrue(text.split('\n')[1].startswith('🎯 Onamga'))
        self.assertIn('✨ Onangizdan boshlang.', text)
        with Clock(at('2026-12-09T21:00')), mock.patch('ai.evening_advice', return_value='Ertaga hisobotdan boshlang.'):
            self.bot.remind()
        text = self.api.sent()[-1]['text']
        self.assertIn('✨ Murabbiy:\nErtaga hisobotdan boshlang.', text)
        coach = web.coach(self.store, at('2026-12-09T22:00').date())
        self.assertEqual(coach, {'focus': [b], 'text': 'Ertaga hisobotdan boshlang.'})

    def test_evening_falls_back_to_rule_tips(self):
        self.store.add(1, 'work', 'Hisobot', '2026-12-09', None, 'a')
        self.store.set('morning_day', '2026-12-09')
        self.store.set('closed_day', '2026-12-08')
        with Clock(at('2026-12-09T21:00')), mock.patch('ai.evening_advice', return_value=None):
            self.bot.remind()
        self.assertIn('🧠 Maslahat', self.api.sent()[-1]['text'])


class WebAITests(unittest.TestCase):
    # Faqat server tayyorlovi olinadi: veb testlarning o'zi test_web'da ishlaydi.
    setUp, tearDown, call = test_web.WebTests.setUp, test_web.WebTests.tearDown, test_web.WebTests.call

    def test_quick_add_and_split(self):
        parsed = {'category': 'work', 'title': 'Hisobot', 'day': now_day(), 'time': None, 'repeat': None}
        with mock.patch('ai.available', return_value=True), mock.patch('ai.parse_task', return_value=parsed):
            status, data = self.call('/api/quick', {'text': 'bugun hisobot'})
        self.assertEqual(status, 200)
        self.assertTrue(data['ai'])
        added = [t for t in data['tasks'] if t['id'] == data['added']][0]
        self.assertEqual(added['title'], 'Hisobot')
        with mock.patch('ai.available', return_value=True), mock.patch('ai.split_task', return_value=['A', 'B']):
            status, data = self.call('/api/tasks/%d' % added['id'], {'action': 'split'})
        self.assertEqual(sorted(t['title'] for t in data['tasks']), ['A', 'B', 'Hisobot'])

    def test_quick_add_without_ai_is_refused(self):
        status, data = self.call('/api/quick', {'text': 'bugun hisobot'})
        self.assertEqual(status, 400)
        self.assertFalse(self.call('/api/tasks')[1]['ai'])


def now_day():
    from storage import now
    return now().date().isoformat()


if __name__ == '__main__':
    unittest.main()
