import json
import re
import secrets
from datetime import date, datetime, timedelta
import ai
import backup
import content
import habits
import insights
import priority
import steps
from storage import REPEATS, TZ, ai_limit, next_occurrence, now, public, repeat_label, valid_repeat
from telegram_api import APIError

CATEGORIES = {'work': '💼 Ish', 'career': '📈 Karyera', 'family': '🏡 Oila', 'personal': '🌱 Shaxsiy'}
AI_SPENT = '✨ Bugungi AI chegarasi tugadi (kuniga %d ta), ertaga yangilanadi.'


def home():
    return {'keyboard': [(['🎬 Kontent'] if content.enabled() else []) + ['☀️ Bugungi ishlar'], ['➕ Vazifa qo‘shish'],
                         ['🔁 Doimiy ishlar', '📂 Bo‘limlar'], ['📋 Barcha vazifalar', '📈 Natijalar', '🗂 Arxiv']],
            'resize_keyboard': True, 'input_field_placeholder': 'Vazifa yozing yoki tugmani tanlang'}


def commands(admin=False):
    """Telegram menyusidagi buyruqlar; odam qo'shish va chiqarish faqat ommaviy bot egasiga ko'rinadi."""
    rows = [('start', 'Bosh menyu'), ('app', 'Ilovani ochish')]
    if admin:
        rows += [('taklif', 'Yangi odamga taklif havolasi'), ('odamlar', 'Kimlar foydalanadi, chiqarish')]
    if content.enabled():
        rows.append(('kontent', 'Kontent reja: oylik limit va bugungi kontent'))
    rows.append(('odat', 'Doimiy ishlar: seriya va o‘sish grafigi'))
    if steps.enabled():
        rows.append(('qadam', 'Qadamlar (Apple Health): bugun va sozlash'))
    rows += [('natija', 'Natijalar: ball, seriya, grafik'), ('sozlamalar', 'Ertalabki va kechki xabar vaqti'),
             ('zaxira', 'Hamma ma’lumotning nusxasini olish'), ('sayt', 'Brauzer yoki kompyuterdan kirish'),
             ('help', 'Yordam'), ('cancel', 'Bekor qilish')]
    return [{'command': name, 'description': text} for name, text in rows]


DAYS = ('dushanba', 'seshanba', 'chorshanba', 'payshanba', 'juma', 'shanba', 'yakshanba')
MONTHS = ('yanvar', 'fevral', 'mart', 'aprel', 'may', 'iyun', 'iyul', 'avgust', 'sentabr', 'oktabr', 'noyabr', 'dekabr')


def done_label(done_at):
    if not done_at:
        return 'avvalroq'
    day = date.fromisoformat(done_at[:10])
    today = now().date()
    if day == today:
        return 'bugun'
    if day == today - timedelta(days=1):
        return 'kecha'
    return '%d-%s' % (day.day, MONTHS[day.month - 1])


# Eski klaviaturadagi «Bajarilganlar» tugmasi ham arxivni ochadi.
VIEWS = {'☀️ Bugungi ishlar': 'today', '📋 Barcha vazifalar': 'all', '🗂 Arxiv': 'done', '✅ Bajarilganlar': 'done'}


def parse_clock(text):
    """«9», «9:30», «09.30» → 'HH:MM'; tushunmasa — None."""
    found = re.fullmatch(r'(\d{1,2})(?:[:. ](\d{2}))?', text.strip())
    if not found or int(found[1]) > 23 or int(found[2] or 0) > 59:
        return None
    return '%02d:%02d' % (int(found[1]), int(found[2] or 0))


def parse_day(text, today):
    """«ertaga», «juma», «25.12», «25-dekabr», «2026-12-25» → sana; yili aytilmasa — eng yaqin kelgusi sana."""
    text = priority.normalize(text.strip())
    if text in ('bugun', 'ertaga', 'indin', 'indinga'):
        return today + timedelta(days={'bugun': 0, 'ertaga': 1}.get(text, 2))
    for number, name in enumerate(DAYS):
        if re.fullmatch(name + r'( kuni|ga)?', text):
            return today + timedelta(days=(number - today.weekday()) % 7 or 7)
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            return date.fromisoformat(text)
        found = re.fullmatch(r'(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?', text)
        month = int(found[2]) if found else None
        if not found:
            found = re.fullmatch(r'(\d{1,2})[- ]?([a-z]+)', text)
            month = MONTHS.index(found[2]) + 1 if found and found[2] in MONTHS else None
        if not month:
            return None
        if found.lastindex == 3:
            return date(int(found[3]), month, int(found[1]))
        day = date(today.year, month, int(found[1]))
        return day if day >= today else day.replace(year=today.year + 1)
    except ValueError:
        return None


def brief(title, size=80):
    return title if len(title) <= size else title[:size - 1].rstrip() + '…'


def keyboard(rows):
    return {'inline_keyboard': [[{'text': label, 'callback_data': data} for label, data in row] for row in rows]}


# Kunlik xabarlar: nomi, odatdagi soati, tanlash mumkin bo'lgan soatlar.
DIGESTS = {'morning': ('☀️ Ertalabki reja', '8', ('6', '7', '8', '9', 'off')),
           'content': ('🎬 Kontent eslatmasi', '12', ('10', '12', '15', '18', 'off')),
           'evening': ('🌙 Kun yakuni', '21', ('20', '21', '22', 'off'))}


class Bot:
    def __init__(self, api, store, webapp_url=None, push=None, username=None):
        self.api, self.store, self.webapp_url, self.push = api, store, webapp_url, push
        self.username = username
        self.pressed = None  # Tugmasi bosilgan xabar: ro'yxat va tafsilot yangi xabarsiz shu joyda almashadi.
        self.tries = {}

    def site_link(self, owner):
        if not self.webapp_url:
            self.send(owner, 'Sayt hali ulanmagan (WEBAPP_URL sozlanmagan).')
            return
        code = self.store.new_login(owner)
        # Havola faqat tugmada: matnda bo'lsa Telegram oldindan ko'rish uchun uni ochib yuboradi.
        self.send(owner, '🌐 Saytga kirish havolasi. U 10 daqiqa va faqat bir marta ishlaydi — '
                  'uni hech kimga yubormang.\n\nTelefonda ochgach, brauzer menyusidan «Bosh ekranga qo‘shish» '
                  'ni tanlasangiz, Rejam alohida ilova bo‘lib turadi.',
                  {'inline_keyboard': [[{'text': '🌐 Saytni ochish', 'url': self.webapp_url + '/login?code=' + code}]]})

    def open_app(self, owner, text):
        if self.webapp_url:
            self.send(owner, text, {'inline_keyboard': [[
                {'text': '📱 Ilovani ochish', 'web_app': {'url': self.webapp_url}}]]})
        else:
            self.send(owner, text)

    def send(self, owner, text, markup=None):
        # Telegram 4096 belgidan uzun xabarni butunlay rad etadi.
        return self.api.call('sendMessage', chat_id=owner, text=brief(text, 4000), reply_markup=markup or home())

    def show(self, owner, text, markup=None):
        """Tugma bosilgan bo'lsa o'sha xabarni almashtiradi (chat to'lib ketmaydi), aks holda yangi xabar."""
        if self.pressed:
            try:
                return self.api.call('editMessageText', chat_id=owner, message_id=self.pressed['message_id'],
                                     text=brief(text, 4000), reply_markup=markup or {'inline_keyboard': []})
            except APIError as exc:
                if 'not modified' in exc.description:
                    return None
                if exc.temporary:
                    raise
        return self.send(owner, text, markup)

    def drop_button(self, owner, data):
        """Bajarilgan ishning tugmasi xabardan yo'qoladi: qaysi biri qolgani ko'rinib turadi."""
        if not self.pressed:
            return
        rows = self.pressed.get('reply_markup', {}).get('inline_keyboard', [])
        kept = [row for row in rows if all(button.get('callback_data') != data for button in row)]
        try:
            self.api.call('editMessageReplyMarkup', chat_id=owner, message_id=self.pressed['message_id'],
                          reply_markup={'inline_keyboard': kept})
        except APIError:
            pass  # Eski xabarni tahrirlab bo'lmasa ham ish belgilandi.

    def draft(self, owner=None):
        value = self.store.mine(owner, 'draft')
        draft = json.loads(value) if value else None
        if draft and draft.get('at', '9') < (now() - timedelta(hours=1)).isoformat():
            return None  # Yarim yo'lda tashlab ketilgan qo'shish keyingi xabarni yutib yubormasin.
        return draft

    def save_draft(self, owner, value):
        self.store.set_mine(owner, 'draft', json.dumps(dict(value, at=now().isoformat())) if value else '')

    def handle(self, update):
        cb = update.get('callback_query')
        msg = cb.get('message', {}) if cb else update.get('message', {})
        sender = cb.get('from', {}) if cb else msg.get('from', {})
        if msg.get('chat', {}).get('type') != 'private':
            if cb:
                self.ack(cb['id'])
            return
        owner = sender.get('id')
        if not owner or msg['chat']['id'] != owner:
            return
        text = (msg.get('text') or msg.get('caption') or '').strip()
        configured = self.store.get('owner')
        if not configured:
            expected = '/start ' + self.store.get('pair_code', 'NOT-CONFIGURED')
            if cb or not secrets.compare_digest(text.encode(), expected.encode()):
                if cb:
                    self.ack(cb['id'])
                self.send(owner, 'Bu shaxsiy bot. Kompyuterda ko‘rsatilgan ulanish havolasini oching.')
                return
            self.store.set('owner', owner)
            self.store.set('pair_code', '')
            self.send(owner, 'Salom! Men Rejam — kundalik ishlaringiz uchun yordamchi.\n\nVazifa qo‘shing yoki bo‘limni tanlang.')
            if self.webapp_url:
                self.open_app(owner, 'Vazifalarni qulay ko‘rish uchun ilovani oching:')
            return
        if not self.store.allowed(owner):
            if cb:
                self.ack(cb['id'])
            self.stranger(owner, sender, '' if cb else text)
            return
        if cb:
            # Eslatmadagi tez tugmalar yangi xabar yubormaydi: natija tepada qisqa yozuv bo'lib chiqadi.
            data = cb.get('data', '')
            slow = data.startswith('split:')
            if slow:  # AI javobini kutib tugma «osilib» turmasin.
                self.ack(cb['id'], '✨ AI o‘ylayapti…')
            self.pressed = msg if msg.get('message_id') and data.split(':')[0] not in ('draft', 'cancel') else None
            answer = None
            try:
                answer = self.callback(owner, data)
            finally:
                self.pressed = None
                if not slow:
                    self.ack(cb['id'], answer)
        elif msg.get('voice') or msg.get('audio'):
            self.voice(owner, msg.get('voice') or msg['audio'])
        else:
            self.message(owner, text)

    def stranger(self, owner, sender, text):
        """Ro'yxatda yo'q odam: ommaviy botga faqat bir martalik taklif havolasi bilan kiradi."""
        bare = {'remove_keyboard': True}
        if not public():
            self.send(owner, 'Bu shaxsiy bot. Kirish faqat egasi uchun ochiq.')
            return
        code = text[7:].strip() if text.startswith('/start ') else ''
        name = brief(' '.join(filter(None, (sender.get('first_name'), sender.get('last_name')))) or 'Ismsiz', 40)
        if not code:
            self.send(owner, '🔒 Kirish faqat taklif bilan. Bot egasidan havola so‘rang.', bare)
        elif not self.store.join(owner, code, name, sender.get('username')):
            self.send(owner, '🔒 Bu havola ishlatilgan yoki muddati o‘tgan. Bot egasidan yangisini so‘rang.', bare)
        else:
            self.send(owner, 'Salom, %s! Men Rejam — kundalik ishlaringiz uchun yordamchi.\n\n'
                      'Ishingizni oddiy gap bilan yozing, masalan: «ertaga soat 10 da shifokorga borish». '
                      'Vaqti kelganda o‘zim eslataman.\n\n'
                      '🔒 Vazifalaringizni botdagi boshqa odamlar ko‘rmaydi. Ular bot egasining serverida saqlanadi, '
                      'AI yordam berganda esa matni Google’ga (Gemini) yuboriladi. Parol va karta raqamlarini yozmang.' % name)
            if self.webapp_url:
                self.open_app(owner, 'Vazifalarni qulay ko‘rish uchun ilovani oching:')

    def invite(self, owner):
        link = 'https://t.me/%s?start=%s' % (self.username, self.store.invite())
        self.send(owner, '👇 Pastdagi xabarni kerakli odamga yuboring. Havola bitta odam uchun, 7 kun ishlaydi.\n'
                  'Yana bir odam uchun yana /taklif deb yozing.')
        self.send(owner, 'Sizni Rejam botiga taklif qilaman — kundalik ishlar va eslatmalar uchun.\n'
                  'Havolani ochib, START ni bosing:\n' + link)

    def members(self, owner):
        rows = self.store.members()
        lines = ['👥 Botdagi odamlar: %d ta (sizdan tashqari)' % len(rows), '']
        for i, r in enumerate(rows, 1):
            lines.append('%d. %s%s — %s' % (i, r['name'], ' (@%s)' % r['username'] if r['username'] else '', done_label(r['joined'])))
        lines.append('\nChiqarish uchun ismini bosing.' if rows else 'Hali hech kim yo‘q.')
        lines.append('Odam qo‘shish: /taklif')
        self.show(owner, '\n'.join(lines), keyboard([[('🚪 ' + r['name'], 'mem:%d' % r['owner'])] for r in rows[:90]]))

    def member_button(self, owner, action, user):
        row = next((r for r in self.store.members() if r['owner'] == user), None)
        if action == 'mem' and row:
            self.show(owner, '🚪 %s botdan chiqarilsinmi?\n\nUnga bot va ilova darhol yopiladi. Vazifalari o‘chmaydi: '
                      'qayta taklif qilsangiz, davom etadi.' % row['name'],
                      keyboard([[('Ha, chiqarish', 'memdel:%d' % user)], [('Yo‘q, qolsin', 'memlist:0')]]))
            return None
        gone = action == 'memdel' and self.store.remove_member(user)
        self.members(owner)
        return 'Chiqarildi: ' + row['name'] if gone and row else None

    def ack(self, callback_id, text=None):
        try:
            self.api.call('answerCallbackQuery', callback_query_id=callback_id, **({'text': text} if text else {}))
        except APIError as exc:
            if exc.code != 400:  # Telegramda eskirgan callbackni qayta ishlash mumkin.
                raise

    def begin(self, owner, title=None, category=None):
        draft = {'id': secrets.token_hex(5), 'stage': 'category', 'title': title, 'category': category}
        self.save_draft(owner, draft)
        if category:
            self.ask_title(owner, draft)
        else:
            self.send(owner, 'Qaysi bo‘limga qo‘shamiz?', keyboard([
                [(name, 'draft:%s:cat:%s' % (draft['id'], key))] for key, name in CATEGORIES.items()
            ] + [[('Bekor qilish', 'cancel:' + draft['id'])]]))

    def ask_title(self, owner, draft):
        if draft['title']:
            self.ask_day(owner, draft)
        else:
            draft['stage'] = 'title'
            self.save_draft(owner, draft)
            self.send(owner, 'Vazifani yozing. Masalan: «20 daqiqa ingliz tili».\nBekor qilish: /cancel')

    def ask_day(self, owner, draft):
        draft['stage'] = 'day'
        self.save_draft(owner, draft)
        prefix = 'draft:' + draft['id'] + ':day:'
        self.send(owner, 'Qachon qilasiz?\nBoshqa kunni shunchaki yozing: juma, 25.12 yoki 25-dekabr.', keyboard([
            [('Bugun', prefix + 'today'), ('Ertaga', prefix + 'tomorrow')],
            [('🔁 Doimiy', prefix + 'repeat'), ('Sanasiz', prefix + 'none')],
            [('Bekor qilish', 'cancel:' + draft['id'])]]))

    def ask_repeat(self, owner, draft):
        draft['stage'] = 'repeat'
        self.save_draft(owner, draft)
        prefix = 'draft:' + draft['id'] + ':repeat:'
        self.send(owner, 'Qanchalik tez-tez?', keyboard([
            [('Har kuni', prefix + 'daily')], [('Ish kunlari (Du–Ju)', prefix + 'weekdays')],
            [('Har hafta — ' + DAYS[now().weekday()], prefix + 'weekly')], [('Kun ora (2 kunda bir)', prefix + 'alt')],
            [('Har oy — %d-sana' % now().day, prefix + 'm%d' % now().day)],
            [('Bekor qilish', 'cancel:' + draft['id'])]]))

    def choose_day(self, owner, draft, day):
        draft['day'] = day
        if day is None:
            self.finish(owner, draft)
            return
        draft['stage'] = 'reminder'
        self.save_draft(owner, draft)
        question = ('Har safar soat nechada eslatay? Masalan 20:00 (Toshkent vaqti).' if draft.get('repeat')
                    else 'Eslatma kerakmi? Vaqt yozing, masalan 18:30 (Toshkent vaqti).')
        self.send(owner, question,
                  keyboard([[('Eslatmasiz', 'draft:' + draft['id'] + ':reminder:none')],
                            [('Bekor qilish', 'cancel:' + draft['id'])]]))

    def finish(self, owner, draft, reminder=None):
        task_id = self.store.add(owner, draft['category'], draft['title'], draft.get('day'), reminder, draft['id'],
                                 draft.get('repeat'))
        self.save_draft(owner, None)
        self.send(owner, '✅ Saqlandi!')
        self.detail(owner, task_id)

    def typing(self, owner):
        try:
            self.api.call('sendChatAction', chat_id=owner, action='typing')
        except APIError:
            pass

    def when_text(self, row):
        today = now().date()
        if not row['day']:
            when = 'Sanasiz'
        else:
            day = date.fromisoformat(row['day'])
            when = {0: 'Bugun', 1: 'Ertaga'}.get((day - today).days, '%d-%s, %s' % (day.day, MONTHS[day.month - 1], DAYS[day.weekday()]))
        if row['reminder']:
            when += ', ' + row['reminder'][11:16]
        if row['repeat']:
            when = '🔁 ' + repeat_label(row['repeat']) + ' · ' + when
        return when

    def quick_add(self, owner, text):
        """Oddiy gap: AI bo'lim, sana, vaqt va takrorlanishni o'zi aniqlaydi; bo'lmasa odatdagi savollar."""
        if ai.available() and not self.store.ai_take(owner):
            self.send(owner, AI_SPENT % ai_limit() + ' Oddiy usulda qo‘shamiz:')
        elif ai.available():
            self.typing(owner)
            parsed = ai.parse_task(text, now())
            if parsed:
                from web import BadRequest, parse_task
                try:
                    category, title, day, reminder, repeat = parse_task(parsed)
                except BadRequest:
                    parsed = None
                else:
                    task_id = self.store.add(owner, category, title, day, reminder, 'ai:' + secrets.token_hex(6), repeat,
                                             parsed.get('priority'), 'ai')
                    row = self.store.task(owner, task_id)
                    self.send(owner, '✨ Qo‘shildi:\n\n%s\n%s · %s%s' % (
                        row['title'], CATEGORIES[category], self.when_text(row),
                        '' if repeat else '\nMuhimlik: ' + priority.label(row['priority'])),
                              keyboard([[('🗑 Bekor qilish', 'del:%d' % task_id), ('✏️ Ochish', 'task:%d' % task_id)]]))
                    return
            else:
                self.send(owner, '⏳ AI hozir javob bermadi (Google serverlari band bo‘lishi mumkin). Oddiy usulda qo‘shamiz:')
        self.begin(owner, title=text)

    def voice(self, owner, voice):
        """Ovozli xabar: AI eshitib, undagi vazifalarni (bir nechta bo'lsa ham) o'zi qo'shadi."""
        from web import BadRequest, parse_task
        if not ai.available():
            self.send(owner, 'Ovozli vazifa uchun AI ulanishi kerak. Hozircha matn bilan yozing.')
            return
        if voice.get('duration', 0) > 120:
            self.send(owner, 'Ovozli xabar 2 daqiqadan qisqa bo‘lsin.')
            return
        if not self.store.ai_take(owner):
            self.send(owner, AI_SPENT % ai_limit() + ' Hozircha matn bilan yozing.')
            return
        self.typing(owner)
        # Telegram ovozi — OGG/Opus.
        tasks = ai.parse_voice(self.api.download(voice['file_id']), voice.get('mime_type') or 'audio/ogg', now())
        if tasks is None:
            self.send(owner, '⏳ AI hozir javob bermadi. Birozdan keyin qayta yuboring yoki matn bilan yozing.')
            return
        added = []
        for task in tasks:
            try:
                category, title, day, reminder, repeat = parse_task(task)
            except BadRequest:
                continue
            added.append(self.store.task(owner, self.store.add(owner, category, title, day, reminder,
                         'ai:' + secrets.token_hex(6), repeat, task.get('priority'), 'ai')))
        if not added:
            self.send(owner, '🎙 Vazifa eshitilmadi. Masalan shunday ayting: «ertaga soat to‘qqizda shifokorga borish».')
            return
        self.send(owner, '🎙 Qo‘shildi:\n\n' + '\n\n'.join('%s\n%s · %s' % (
            r['title'], CATEGORIES[r['category']], self.when_text(r)) for r in added),
            keyboard([[('🗑 ' + brief(r['title'], 24), 'del:%d' % r['id']), ('✏️ Ochish', 'task:%d' % r['id'])] for r in added]))

    def split(self, owner, row):
        self.typing(owner)
        if self.store.has_steps(owner, row['id']):
            self.send(owner, '«%s» allaqachon qadamlarga bo‘lingan. Avval o‘shalarni tugating yoki o‘chiring.' % row['title'])
            return 'Allaqachon bo‘lingan'
        if not self.store.ai_take(owner):
            self.send(owner, AI_SPENT % ai_limit())
            return 'AI chegarasi tugadi'
        steps = ai.split_task(row['title'])
        if not steps:
            self.send(owner, '⏳ AI hozir javob bermadi, keyinroq urinib ko‘ring.')
            return 'AI hozir javob bermadi, keyinroq urinib ko‘ring'
        self.store.add_steps(owner, row, steps)
        self.send(owner, '✨ «%s» qadamlarga bo‘lindi:\n\n' % row['title'] + '\n'.join('%d. %s' % (i, s) for i, s in enumerate(steps, 1))
                  + '\n\nHar biri %s bo‘limiga alohida vazifa bo‘lib qo‘shildi.' % CATEGORIES[row['category']])
        return 'Qadamlar qo‘shildi ✨'

    def message(self, owner, text):
        if text in ('/sayt', '/start sayt'):
            self.save_draft(owner, None)
            self.site_link(owner)
        elif text in ('/start', '/cancel', '/menu') or (public() and text.startswith('/start ')):
            self.save_draft(owner, None)
            if public() and self.store.is_admin(owner):
                try:
                    self.api.call('setMyCommands', commands=commands(admin=True), scope={'type': 'chat', 'chat_id': owner})
                except APIError:
                    pass  # Menyuda ko'rinmasa ham buyruqlar ishlaydi.
                self.send(owner, 'Nima qilamiz?\n\n➕ Odam qo‘shish: /taklif\n👥 Kimlar bor: /odamlar')
            else:
                self.send(owner, 'Nima qilamiz?')
        elif public() and self.store.is_admin(owner) and text in ('/taklif', '/odamlar'):
            self.save_draft(owner, None)
            self.invite(owner) if text == '/taklif' else self.members(owner)
        elif text == '/app':
            self.open_app(owner, 'Ilova:' if self.webapp_url else 'Ilova hali ulanmagan (WEBAPP_URL sozlanmagan).')
        elif text in ('/help', '/settings'):
            self.send(owner, 'Vazifa matnini yuboring yoki «Vazifa qo‘shish»ni bosing.\n'
                      'Bo‘lim → vazifa → sana → eslatma. Sana va eslatma ixtiyoriy.\n'
                      'Vazifani ochib ✅ bosish bilan bajarilgan deb belgilaysiz.\n'
                      '«Bugungi ishlar»da muddati o‘tgan vazifalar ham ko‘rinadi.\n'
                      '🔁 Doimiy: «Qachon?» savolida «Doimiy»ni tanlang — har kuni, ish kunlari, har hafta yoki kun ora.\n'
                      '🔁 Doimiy ishlar: seriya 🔥, 30 kunlik foiz va o‘sish grafigi (/odat).\n'
                      + ('👟 Qadamlar: iPhone Apple Health’dan avtomatik, kunlik maqsad bilan (/qadam).\n' if steps.enabled() else '') +
                      '🎙 Ovozli xabar ham bo‘ladi: AI eshitib, vazifalarni o‘zi qo‘shadi.\n'
                      'Eslatma: vaqtida, keyin 2 va yana 4 soatdan so‘ng (kechasi bezovta qilmaydi); bajarilmasa ertalabki xabarda.\n'
                      '⚙️ Ertalabki va kechki xabar vaqti: /sozlamalar\n'
                      '💾 Hamma ma’lumotning nusxasi: /zaxira\n'
                      '📈 Natijalar: haftalik ball, seriya va grafik (/natija).\n'
                      'Vaqt: Toshkent (UTC+5). Bekor qilish: /cancel\n'
                      'Ilova: /app yoki pastdagi «Rejam» tugmasi.\n'
                      'Brauzer yoki kompyuterdan kirish: /sayt')
        elif text == '/zaxira':
            self.save_draft(owner, None)
            self.api.send_file(owner, 'rejam-zaxira-%s.json' % now().date().isoformat(), backup.export(self.store, owner),
                               '💾 Zaxira nusxa: hamma vazifa, arxiv va natijalar. Ichida shaxsiy ishlaringiz bor — '
                               'boshqalarga yubormang.')
        elif text == '/sozlamalar':
            self.save_draft(owner, None)
            self.settings(owner)
        elif text in ('🔁 Doimiy ishlar', '/odat'):
            self.save_draft(owner, None)
            self.habits(owner)
        elif steps.enabled() and (text == '/qadam' or text.startswith('/qadam ')):
            self.save_draft(owner, None)
            arg = text[7:].strip().replace(' ', '')
            if arg:
                if not arg.isdigit() or not 1000 <= int(arg) <= 100000:
                    self.send(owner, 'Maqsadni son bilan yozing, masalan: /qadam 12000 (1 000 – 100 000).')
                    return
                steps.enable(self.store, owner, int(arg))
                self.send(owner, '🎯 Yangi maqsad: %s qadam kuniga.' % steps.fmt(arg))
            self.steps(owner)
        elif content.enabled() and text in ('🎬 Kontent', '/kontent'):
            self.save_draft(owner, None)
            self.content(owner)
        elif text in ('📈 Natijalar', '/natija'):
            self.save_draft(owner, None)
            self.send(owner, insights.text(insights.report(self.store, owner, CATEGORIES)))
        elif text in VIEWS:
            self.save_draft(owner, None)
            self.listing(owner, VIEWS[text])
        elif text == '📂 Bo‘limlar':
            self.save_draft(owner, None)
            self.send(owner, 'Bo‘limni tanlang:', keyboard([[(v, 'list:' + k + ':0')] for k, v in CATEGORIES.items()]))
        elif text == '➕ Vazifa qo‘shish':
            self.begin(owner)
        elif text.startswith('/'):
            self.send(owner, 'Tugmalardan foydalaning. Yordam: /help')
        elif not text or len(text) > 300:
            self.send(owner, 'Vazifani 1–300 belgili matn bilan yozing.')
        else:
            draft = self.draft(owner)
            if not draft:
                self.quick_add(owner, text)
            elif draft['stage'] == 'title':
                draft['title'] = text
                self.ask_day(owner, draft)
            elif draft['stage'] == 'day':
                day = parse_day(text, now().date())
                if not day or day < now().date():
                    self.send(owner, 'Bugungi yoki keyingi kunni yozing. Masalan: ertaga, juma, 25.12 yoki 25-dekabr.')
                    return
                self.choose_day(owner, draft, day.isoformat())
            elif draft['stage'] == 'reminder':
                try:
                    text = parse_clock(text) or ''
                    instant = datetime.fromisoformat(draft['day'] + 'T' + text).replace(tzinfo=TZ)
                    if instant <= now() and draft.get('repeat'):
                        # Bugungi vaqt o'tib ketgan: doimiy vazifa keyingi navbatidan boshlanadi.
                        day = next_occurrence(draft['repeat'], now().date(), now().date() + timedelta(days=1))
                        draft['day'] = day.isoformat()
                        instant = datetime.fromisoformat(draft['day'] + 'T' + text).replace(tzinfo=TZ)
                    if instant <= now():
                        raise ValueError()
                except ValueError:
                    self.send(owner, 'Kelajakdagi vaqtni yozing (masalan 18:30 yoki 9), yoki «Eslatmasiz»ni bosing.')
                    return
                self.finish(owner, draft, instant.isoformat())
            else:
                self.send(owner, 'Avval yuqoridagi tugmadan bo‘limni tanlang. Bekor qilish: /cancel')

    def callback(self, owner, data):
        parts = data.split(':')
        if parts[0] in ('draft', 'cancel'):
            draft = self.draft(owner)
            if not draft or len(parts) < 2 or draft['id'] != parts[1]:
                self.send(owner, 'Bu tugma eskirgan. Yangi vazifa qo‘shishingiz mumkin.')
                return
            if parts[0] == 'cancel':
                self.save_draft(owner, None)
                self.send(owner, 'Bekor qilindi.')
                return
            if len(parts) != 4:
                return
            action, value = parts[2:]
            if action == 'cat' and draft['stage'] == 'category' and value in CATEGORIES:
                draft['category'] = value
                self.ask_title(owner, draft)
            elif action == 'day' and draft['stage'] == 'day' and value == 'repeat':
                self.ask_repeat(owner, draft)
            elif action == 'repeat' and draft['stage'] == 'repeat' and (value in REPEATS or valid_repeat('m:' + value[1:])):
                value = value if value in REPEATS else 'm:' + value[1:]
                draft['repeat'] = value
                self.choose_day(owner, draft, next_occurrence(value, now().date(), now().date()).isoformat())
            elif action == 'day' and draft['stage'] == 'day' and value in ('today', 'tomorrow', 'none'):
                day = None if value == 'none' else (now().date() + timedelta(days=int(value == 'tomorrow'))).isoformat()
                self.choose_day(owner, draft, day)
            elif action == 'reminder' and draft['stage'] == 'reminder' and value == 'none':
                self.finish(owner, draft)
            else:
                self.send(owner, 'Oxirgi yuborilgan savolga javob bering. Bekor qilish: /cancel')
        elif len(parts) == 3 and parts[0] == 'list' and parts[1] in (*CATEGORIES, 'today', 'all', 'done') and parts[2].isdigit():
            self.save_draft(owner, None)
            self.listing(owner, parts[1], int(parts[2]))
        elif len(parts) == 2 and parts[0] == 'add' and parts[1] in CATEGORIES:
            self.begin(owner, category=parts[1])
        elif len(parts) == 2 and parts[0] == 'eve':
            # Kechagi hisobotdagi eski tugma bugungi ishlarni surib yubormasin.
            if parts[1] != now().date().isoformat():
                return 'Bu tugma eskirgan — bugungi hisobotni kuting'
            moved = self.store.postpone_open(owner, now().date())
            self.drop_button(owner, data)
            return ('%d ta ish ertaga ko‘chirildi ➡️ Yaxshi dam oling!' % moved) if moved else 'Ko‘chiradigan ish qolmagan 🎉'
        elif steps.enabled() and len(parts) == 2 and parts[0] == 'steps' and parts[1] in ('guide', 'renew'):
            if parts[1] == 'renew':
                steps.token(self.store, renew=True)
                self.send(owner, '🔑 Kalit yangilandi. Eski kalit endi ishlamaydi — Shortcuts’dagi X-Rejam-Key qiymatini '
                          'pastdagi yangi kalitga almashtiring.')
                self.send(owner, steps.token(self.store))
                return 'Kalit yangilandi'
            self.steps(owner, guide=True)
        elif len(parts) == 3 and parts[0] == 'set' and parts[1] in DIGESTS and parts[2] in DIGESTS[parts[1]][2]:
            self.store.set_mine(owner, parts[1] + '_hour', parts[2])
            self.settings(owner)
            return 'Saqlandi ✅'
        elif len(parts) == 2 and parts[0] == 'hdone' and parts[1].isdigit():
            row = self.store.task(owner, int(parts[1]))
            if not row or not row['repeat']:
                return 'Bu doimiy ish topilmadi'
            if not row['day'] or row['day'] > now().date().isoformat():
                return 'Bugun allaqachon bajarilgan ✅'
            self.store.complete(owner, row['id'], True)
            self.habits(owner)
            streak = next((h['streak'] for h in habits.report(self.store, owner)['items'] if h['id'] == row['id']), 0)
            return 'Bajarildi ✅' + (' 🔥 %d ketma-ket!' % streak if streak >= 2 else '')
        elif content.enabled() and len(parts) == 2 and parts[0] in ('cshot', 'cdone') and parts[1].isdigit():
            row = content.get(self.store, owner, int(parts[1]))
            self.drop_button(owner, data)
            if not row or row['status'] == 'posted':
                return 'Bu kontent allaqachon chiqqan ✅' if row else 'Bu kontent o‘chirilgan'
            # Bosqich sakrab o'tilmaydi: avval syomka, keyin chiqdi.
            if row['status'] == 'script':
                content.set_stage(self.store, owner, row, 'shot')
                return '🎥 Syomka bo‘ldi! Endi chiqarish qoldi'
            if parts[0] == 'cshot':
                return 'Syomkasi allaqachon qilingan ✅'
            content.set_stage(self.store, owner, row, 'posted')
            b = next(b for b in content.pace(self.store, owner)['brands'] if b['id'] == row['brand'])
            return '🎉 Chiqdi! %s %s: %d/%d' % (b['emoji'], b['name'], b['posted'], b['goal'])
        elif len(parts) == 2 and parts[0] in ('qdone', 'qtom', 'qsnz') and parts[1].isdigit():
            row = self.store.task(owner, int(parts[1]))
            self.drop_button(owner, data)
            if not row or row['done']:
                return 'Bu ish allaqachon bajarilgan ✅' if row else 'Bu ish o‘chirilgan'
            if parts[0] == 'qsnz':
                until = now() + timedelta(hours=1)
                self.store.snooze(owner, row['id'], until.isoformat())
                return 'Soat %s da yana eslataman ⏰' % until.strftime('%H:%M')
            if parts[0] == 'qtom':
                self.store.tomorrow(owner, row['id'], (now().date() + timedelta(days=1)).isoformat())
                return 'Ertaga ko‘chirildi ➡️'
            self.store.complete(owner, row['id'], True)
            after = self.store.task(owner, row['id'])
            if after['done']:
                return 'Bajarildi ✅ ' + row['title'][:40]
            if after['day'] != row['day']:
                return 'Bajarildi ✅ Keyingi safar: ' + after['day']
            return 'Bu doimiy ish ' + row['day'] + ' kuni bajariladi'
        elif len(parts) == 3 and parts[0] == 'prio' and parts[1].isdigit() and parts[2] in ('1', '2', '3'):
            if not self.store.task(owner, int(parts[1])):
                return
            self.store.set_priority(owner, int(parts[1]), int(parts[2]), 'user')
            self.detail(owner, int(parts[1]))
            return 'Muhimlik: ' + priority.LEVELS[int(parts[2])]
        elif (public() and self.store.is_admin(owner) and len(parts) == 2 and parts[0] in ('mem', 'memdel', 'memlist')
              and parts[1].isdigit()):
            return self.member_button(owner, parts[0], int(parts[1]))
        elif len(parts) == 2 and parts[1].isdigit():
            task_id = int(parts[1])
            if not self.store.task(owner, task_id):
                return
            if parts[0] == 'del':
                self.store.delete(owner, task_id)
                self.drop_button(owner, data)
                return 'Bekor qilindi 🗑'
            if parts[0] == 'split':
                return self.split(owner, self.store.task(owner, task_id))
            if parts[0] == 'done':
                self.store.complete(owner, task_id, True)
            elif parts[0] == 'undo':
                self.store.complete(owner, task_id, False)
            elif parts[0] == 'tomorrow':
                self.store.tomorrow(owner, task_id, (now().date() + timedelta(days=1)).isoformat())
                self.detail(owner, task_id)
                return 'Ertaga ko‘chirildi ➡️'
            elif parts[0] != 'task':
                return
            self.detail(owner, task_id)

    def listing(self, owner, view, offset=0):
        rows = self.store.listing(owner, view, now().date().isoformat(), offset)
        title = {'today': '☀️ Bugungi ishlar', 'all': '📋 Barcha vazifalar', 'done': '🗂 Arxiv — bajarilgan ishlar'}.get(view, CATEGORIES.get(view))
        body, buttons = [title], []
        for i, row in enumerate(rows[:8], offset + 1):
            overdue = ' · muddati o‘tgan' if row['day'] and row['day'] < now().date().isoformat() and not row['done'] else ''
            when = ('✅ ' + done_label(row['done_at'])) if view == 'done' else (row['day'] or 'Sanasiz')
            if row['repeat'] and view != 'done':
                when = '🔁 ' + repeat_label(row['repeat']).lower() + ', keyingi: ' + when
            mark = priority.MARKS.get(row['priority'], '') + ' ' if view != 'done' and not row['repeat'] else ''
            body.append('%s. %s%s\n   %s · %s%s' % (i, mark, brief(row['title'], 200), CATEGORIES[row['category']], when, overdue))
            buttons.append([('%s. %s' % (i, row['title'][:42]), 'task:' + str(row['id']))])
        if not rows:
            body.append('Hozircha vazifa yo‘q 🌿')
        nav = []
        if offset:
            nav.append(('← Oldingi', 'list:%s:%s' % (view, max(0, offset - 8))))
        if len(rows) > 8:
            nav.append(('Keyingi →', 'list:%s:%s' % (view, offset + 8)))
        if nav:
            buttons.append(nav)
        if view in CATEGORIES:
            buttons.append([('➕ Shu bo‘limga qo‘shish', 'add:' + view)])
        self.show(owner, '\n\n'.join(body), keyboard(buttons) if buttons else None)

    def habits(self, owner):
        data = habits.report(self.store, owner)
        buttons = [[('✅ ' + h['title'][:40], 'hdone:%d' % h['id'])] for h in data['items'] if h['due']]
        if self.webapp_url and data['items']:
            buttons.append([{'text': '📈 Grafikni ochish', 'web_app': {'url': self.webapp_url + '#habits'}}])
        rows = [[b if isinstance(b, dict) else {'text': b[0], 'callback_data': b[1]} for b in row] for row in buttons]
        self.show(owner, habits.text(data), {'inline_keyboard': rows} if rows else None)

    def content_buttons(self, owner, today):
        return [[('✅ Chiqdi: ' + brief(r['title'], 34), 'cdone:%d' % r['id']) if r['status'] == 'shot'
                 else ('🎥 Syomka bo‘ldi: ' + brief(r['title'], 28), 'cshot:%d' % r['id'])]
                for r in content.due(self.store, owner, today)[:5]]

    def content(self, owner):
        rows = keyboard(self.content_buttons(owner, now().date()))['inline_keyboard']
        if self.webapp_url:
            rows.append([{'text': '🎬 Kontent rejani ochish', 'web_app': {'url': self.webapp_url + '#content'}}])
        self.show(owner, content.text(self.store, owner), {'inline_keyboard': rows} if rows else None)

    def steps(self, owner, guide=None):
        if not self.webapp_url:
            self.send(owner, 'Qadamlar uchun bot internetdagi serverda (WEBAPP_URL bilan) ishlashi kerak.')
            return
        if not steps.habit_id(self.store, owner) or not self.store.get('steps_token'):
            steps.enable(self.store, owner)
        synced = self.store.last_steps_sync(owner)
        show_guide = guide if guide is not None else not synced
        buttons = [[('⚙️ Sozlash yo‘riqnomasi', 'steps:guide')]] if not show_guide else []
        buttons.append([('🔑 Kalitni yangilash', 'steps:renew')])
        if self.webapp_url:
            buttons.append([{'text': '📈 Grafik', 'web_app': {'url': self.webapp_url + '#habits'}}])
        rows = [[b if isinstance(b, dict) else {'text': b[0], 'callback_data': b[1]} for b in row] for row in buttons]
        self.send(owner, steps.text(self.store, owner, self.webapp_url, show_guide)
                  + ('' if show_guide else '\n\nMaqsadni o‘zgartirish: /qadam 12000'), {'inline_keyboard': rows})
        if show_guide:
            self.send(owner, steps.token(self.store))

    def detail(self, owner, task_id):
        row = self.store.task(owner, task_id)
        if not row:
            return
        text = '%s\n\n%s\n📅 %s\n%s' % (row['title'], CATEGORIES[row['category']], row['day'] or 'Sanasiz',
             '✅ Bajarilgan' if row['done'] else '⏳ Rejada')
        if row['repeat']:
            text += '\n🔁 ' + repeat_label(row['repeat']) + (' (' + DAYS[date.fromisoformat(row['day']).weekday()] + ')'
                                                     if row['repeat'] == 'weekly' else '')
        if row['reminder']:
            text += '\n🔔 ' + row['reminder'][11:16] + ' (Toshkent)'
        if not row['repeat'] and not row['done']:
            text += '\nMuhimlik: %s%s' % (priority.label(row['priority']),
                                          {'ai': ' · ✨ AI', 'user': ' · o‘zingiz'}.get(row['prio_by'], ''))
        buttons = [[('↩️ Qayta ochish', 'undo:' + str(task_id))]] if row['done'] else [
            [('✅ Bajarildi', 'done:' + str(task_id))], [('Ertaga ko‘chirish', 'tomorrow:' + str(task_id))]]
        if not row['repeat'] and not row['done']:
            # Bosilgan daraja — foydalanuvchi tanlovi; AI endi unga tegmaydi.
            buttons.append([(('• ' if row['priority'] == level else '') + priority.LEVELS[level],
                             'prio:%d:%d' % (task_id, level)) for level in (1, 2, 3)])
        if ai.available() and not row['done']:
            buttons.append([('✨ Qadamlarga bo‘lish', 'split:' + str(task_id))])
        buttons.append([('Bo‘limga qaytish', 'list:' + row['category'] + ':0')])
        self.show(owner, text, keyboard(buttons))

    def settings(self, owner):
        lines, rows = ['⚙️ Sozlamalar', ''], []
        for key, (name, default, options) in DIGESTS.items():
            if key == 'content' and not content.enabled():
                continue
            value = self.store.mine(owner, key + '_hour', default)
            lines.append('%s: %s' % (name, 'o‘chiq' if value == 'off' else value + ':00'))
            rows.append([(('• ' if o == value else '') + ('O‘chiq' if o == 'off' else {'morning': '☀️ ', 'content': '🎬 '}.get(key, '🌙 ') + o),
                          'set:%s:%s' % (key, o)) for o in options])
        self.show(owner, '\n'.join(lines) + '\n\nVaqtni pastdan tanlang (Toshkent vaqti):', keyboard(rows))

    def hour(self, owner, key):
        """Ertalabki yoki kechki xabar soati; o'chirilgan bo'lsa — None."""
        value = self.store.mine(owner, key + '_hour', DIGESTS[key][1])
        return int(value) if value.isdigit() else None

    def notify(self, owner, text, buttons, push_title, push_body):
        """Vaqtinchalik xatoda APIError chiqadi (xabar keyingi aylanishda qayta yuboriladi), doimiysida — yo'q."""
        try:
            self.send(owner, text, keyboard(buttons))
            self.tries.pop((owner, text), None)
        except APIError as exc:
            self.tries[owner, text] = self.tries.get((owner, text), 0) + 1
            if exc.temporary and self.tries[owner, text] < 5:
                raise
            self.tries.pop((owner, text), None)
            print('Eslatma yuborilmadi (%s).' % exc.code, flush=True)
        if self.push:
            try:
                self.push(owner, {'title': push_title, 'body': push_body})
            except Exception:
                pass  # Telefon xabari bo'lmasa ham Telegram xabari yetib bordi.

    def remind(self):
        for owner in self.store.people():
            self.remind_person(owner)

    def remind_person(self, owner):
        instant = now()
        # Kechagi kun yopiladi (doimiy ishlar bugunga o'tishidan oldin): grafik uchun nechtasi qolgani.
        self.close_day(owner, instant)
        self.store.roll_repeating(instant.date(), owner)
        for row in self.store.reminders(instant, owner):
            stage = self.store.due_stage(row, instant)
            if not stage:
                continue
            if stage > 1 and row['reminded'] and (instant.hour >= 23 or instant.hour < 7):
                # Takroriy eslatma tunda uyg'otmaydi: ish baribir ertalabki ro'yxatda chiqadi.
                self.store.mark_reminded(row['id'], stage)
                continue
            morning = self.hour(owner, 'morning')
            self.remind_one(row, {1: '🔔 Vaqti bo‘ldi', 2: '⏰ 2 soat o‘tdi, hali bajarilmadi',
                                  3: '⚠️ Hali ham bajarilmagan.' + (' Endi har kuni ertalab %d:00 da eslataman' % morning
                                                                    if morning else '')}[stage], stage == 1)
            # Xabar ketgandan keyin belgilanadi: aloqa uzilsa, eslatma yo'qolmaydi.
            self.store.mark_reminded(row['id'], stage)
        for row in self.store.snoozed(instant, owner):
            self.remind_one(row, '⏰ Siz so‘ragan eslatma', True)
            self.store.snooze(row['owner'], row['id'], None)
        self.morning(owner, instant)
        if content.enabled():
            self.content_nudge(owner, instant)
        self.evening(owner, instant)

    def remind_one(self, row, head, first):
        buttons = [[('✅ Bajarildi', 'qdone:%s' % row['id']), ('➡️ Ertaga', 'qtom:%s' % row['id'])],
                   [('⏰ 1 soatdan keyin', 'qsnz:%s' % row['id'])]]
        self.notify(row['owner'], head + '\n\n' + row['title'] + '\n' + CATEGORIES[row['category']], buttons,
                    ('🔔 ' if first else '⏰ ') + row['title'], CATEGORIES[row['category']] if first else head)

    def close_day(self, owner, instant):
        yesterday = (instant.date() - timedelta(days=1)).isoformat()
        if self.store.mine(owner, 'closed_day') == yesterday:
            return
        self.store.set_mine(owner, 'closed_day', yesterday)
        self.store.save_day(owner, yesterday, len(self.store.done_on(owner, yesterday)),
                            len(self.store.due_today(owner, yesterday)))

    def content_nudge(self, owner, instant):
        """Kunduzi bitta eslatma — faqat bugun chiqadigan kontent bo'lsa yoki jadvaldan ortda qolinsa."""
        today = instant.date().isoformat()
        hour = self.hour(owner, 'content')
        # Kechqurun (bot endi yongan bo'lsa) yuborilmaydi: o'sha payt kun yakuni keladi.
        if hour is None or not hour <= instant.hour < 20 or self.store.mine(owner, 'content_day') == today:
            return
        lines = content.lines(self.store, owner, instant.date())
        if lines:
            self.notify(owner, '🎬 Kontent vaqti! Bugun bittasini chiqaring:\n\n' + '\n'.join(lines),
                        self.content_buttons(owner, instant.date()), '🎬 Kontent vaqti!', lines[0])
        self.store.set_mine(owner, 'content_day', today)

    def morning(self, owner, instant):
        """Har kuni 8:00 da bitta xabar: bugungi va bajarilmay qolgan ishlar, har biri bir bosishda bajariladi."""
        today = instant.date().isoformat()
        hour = self.hour(owner, 'morning')
        if hour is None or instant.hour < hour or self.store.mine(owner, 'morning_day') == today:
            return
        rows = self.store.due_today(owner, today)
        plan_lines = content.lines(self.store, owner, instant.date())
        if not rows and not plan_lines:
            self.store.set_mine(owner, 'morning_day', today)
            return
        late = [r for r in rows if r['day'] < today]
        stats = insights.report(self.store, owner, CATEGORIES, instant.date())
        plan = self.saved(owner, 'ai_morning', today)  # Qayta yuborishda AI'dan ikkinchi marta so'ralmaydi.
        if rows and not plan and ai.available() and self.store.ai_take(owner):
            plan = ai.plan_day(rows, instant.date(), stats)
            if plan:
                self.store.set_mine(owner, 'ai_morning', json.dumps(dict(plan, day=today)))
        # AI tanlagan ishlar, keyin muhimligi yuqorilar ro'yxat boshida turadi.
        rows = sorted(rows, key=lambda r: (not (plan and r['id'] in plan['focus']), r['priority'] or 2))
        count = 'Bugungi rejangiz — %d ta ish:' % len(rows)
        if plan_lines:  # Kontent eng muhimi — ro'yxat boshida.
            lines = ['☀️ Xayrli tong! Avval kontent:'] + plan_lines + (['\n' + count] if rows else [])
        else:
            lines = ['☀️ Xayrli tong! ' + count]
        for r in rows[:15]:
            mark = '🎯 ' if plan and r['id'] in plan['focus'] else '⚠️ ' if r['day'] < today else (
                '🔁 ' if r['repeat'] else '🔴 ' if r['priority'] == 1 else '• ')
            time_part = ' — ' + r['reminder'][11:16] if r['reminder'] and r['day'] == today else ''
            since = ' (%sdan beri)' % done_label(r['day'] + 'T') if r['day'] < today else ''
            lines.append(mark + brief(r['title']) + time_part + since)
        if late:
            lines.append('\n⚠️ %d ta ish muddatidan o‘tgan — bajarilmaguncha har kuni eslataman.' % len(late))
        if plan and plan['message']:
            lines.append('\n✨ ' + plan['message'])
        streak = stats['streak']
        if streak >= 2:
            lines.append('\n🔥 %d kun ketma-ket ish bajaryapsiz — bugun ham davom eting!' % streak)
        buttons = self.content_buttons(owner, instant.date())
        buttons += [[('✅ ' + r['title'][:40], 'qdone:%s' % r['id'])] for r in rows[:8]]
        if buttons:
            lines.append('\nBajarganingizni pastdan bosing 👇')
        self.notify(owner, '\n'.join(lines), buttons,
                    '☀️ Bugungi rejangiz: %d ta ish' % len(rows) if rows else '🎬 Bugun kontent kuni',
                    ('%d tasi muddatidan o‘tgan' % len(late)) if late else 'Ilovani ochib, kunni boshlang')
        self.store.set_mine(owner, 'morning_day', today)

    def saved(self, owner, key, day):
        value = json.loads(self.store.mine(owner, key) or '{}')
        return value if value.get('day') == day else None

    def evening(self, owner, instant):
        """Har kuni 21:00 da kun yakuni: nima bajarildi, nima qoldi; qolganini bir bosishda ertaga suradi."""
        today = instant.date().isoformat()
        hour = self.hour(owner, 'evening')
        if hour is None or instant.hour < hour or self.store.mine(owner, 'evening_day') == today:
            return
        done = self.store.done_on(owner, today)
        left = self.store.due_today(owner, today)
        plan = content.pace(self.store, owner, instant.date())
        posted = content.posted_days(self.store, owner).get(today, 0)
        if not done and not left and not posted and not plan['behind']:
            self.store.set_mine(owner, 'evening_day', today)
            return
        if not done and not left:
            head = '🌙 Kun yakuni'
        elif done and not left:
            head = '🌙 Kun yakuni: bugungi hamma ish bajarildi — %d ta! 🎉' % len(done)
        else:
            head = '🌙 Kun yakuni: %d ta bajarildi, %d ta qoldi' % (len(done), len(left))
        lines = [head]
        if done:
            lines.append('\n✅ Bajarildi:')
            lines += ['• ' + brief(r['title']) for r in done[:10]] + (['…'] if len(done) > 10 else [])
        if left:
            lines.append('\n⏳ Qoldi:')
            lines += ['• ' + brief(r['title']) for r in left[:10]] + (['…'] if len(left) > 10 else [])
            lines.append('\nBajarganingizni belgilang yoki qolganini ertaga suring 👇')
        if plan['brands']:
            lines.append('\n🎬 Kontent: bugun %d ta chiqdi · oyda %d/%d' % (posted, plan['posted'], plan['goal']))
            if plan['behind']:
                lines.append(content.behind_line(plan))
        walked = self.store.steps_since(owner, today).get(today) if steps.enabled() else None
        if walked is not None:
            target = steps.goal(self.store)
            lines.append('\n👟 Qadamlar: %s / %s %s' % (steps.fmt(walked), steps.fmt(target),
                                                         '✅' if walked >= target else '(%d%%)' % round(100 * walked / target)))
        stats = insights.report(self.store, owner, CATEGORIES, instant.date())
        if insights.summary_line(stats):
            lines.append('\n' + insights.summary_line(stats))
        advice = (self.saved(owner, 'ai_evening', today) or {}).get('advice')
        if not advice and ai.available() and self.store.ai_take(owner):
            tomorrow = (instant.date() + timedelta(days=1)).isoformat()
            ahead = [r for r in self.store.open_tasks(owner) if r['day'] == tomorrow]
            advice = ai.evening_advice(done, left, ahead, stats, instant.date())
        if advice:
            self.store.set_mine(owner, 'ai_evening', json.dumps({'day': today, 'advice': advice}))
            lines.append('\n✨ Murabbiy:\n' + advice)
        elif stats['tips']:
            lines.append('\n🧠 Maslahat:\n' + '\n'.join('• ' + tip for tip in stats['tips'][:2]))
        buttons = [[('✅ ' + r['title'][:40], 'qdone:%s' % r['id'])] for r in left[:6]]
        if left:
            buttons.append([('➡️ Qolganini ertaga ko‘chirish', 'eve:' + today)])
        self.notify(owner, '\n'.join(lines), buttons, head,
                    'Ilovani ochib, ertangi rejani ko‘ring' if left else 'Barakalla!')
        self.store.set_mine(owner, 'evening_day', today)
