# Rejam — shaxsiy rejalashtirish boti va ilovasi

[English](README.md) · **O‘zbekcha**

Telegram bot, Mini App va telefonga o‘rnatiladigan veb-ilova (PWA). Uchalasi bitta bazadan ishlaydi: botga yozilgan vazifa ilovada ham turadi.

Interfeys o‘zbekcha, vaqt mintaqasi Toshkent (UTC+5). Bitta foydalanuvchi uchun mo‘ljallangan: begona odam kira olmaydi.

## Imkoniyatlar

- **Tez qo‘shish.** «Ertaga 18:00 da sport» deb yozing yoki **ovozli xabar** yuboring: AI bo‘lim, sana, vaqt, takror va muhimlikni o‘zi ajratadi. AI bo‘lmasa, bot savol-javob bilan qo‘shadi.
- **Eslatmalar.** Vaqtida, keyin 2 va yana 4 soatdan so‘ng. «1 soatdan keyin» tugmasi bor. Takroriy eslatma 23:00–7:00 oralig‘ida kelmaydi. Telegram’dan tashqari telefonga Web Push ham boradi.
- **Ertalabki reja va kun yakuni.** Vaqti `/sozlamalar` da tanlanadi yoki o‘chiriladi.
- **Kontent reja.** Har bir blog yoki brend uchun alohida bo‘lim va oylik limit; holati bo‘laklangan halqada ko‘rinadi. Kontentda g‘oya, matn va link saqlanadi: ssenariy → syomka → chiqdi. Jadvaldan ortda qolish umumiy ballni tushiradi va kunduzi bitta eslatma keladi.
- **Doimiy ishlar.** Har kuni, ish kunlari, kun ora, har hafta, tanlangan hafta kunlari yoki har oy. Seriya, 8 haftalik xarita va o‘sish grafigi bilan.
- **Muhimlik.** Yuqori, o‘rta, past: AI belgilaydi, xohlasangiz o‘zingiz o‘zgartirasiz.
- **Qaytarish.** Adashib bajarilgan yoki o‘chirilgan vazifa bir bosishda qaytadi.
- **Qidiruv, «Keyingi kunlar», arxiv, natijalar** va AI maslahati.
- **Internetsiz ko‘rish.** Ilova oxirgi nusxani ko‘rsatadi; o‘zgartirish uchun internet kerak.
- **Apple Health qadamlari** (ixtiyoriy, iPhone Shortcuts orqali).
- **Zaxira.** Har kuni avtomatik nusxa (oxirgi 7 kun) va `/zaxira` buyrug‘i bilan JSON fayl.

## Tuzilishi

```mermaid
flowchart LR
  TG[Telegram] -- long polling --> BOT[bot.py]
  APP[Mini App / PWA] -- HTTPS --> WEB[web.py]
  IOS[iPhone Shortcuts] -- qadamlar --> WEB
  BOT --> DB[(SQLite)]
  WEB --> DB
  BOT & WEB --> AI[ai.py → Gemini]
  BOT --> PUSH[webpush.py → telefon]
  DB --> BACKUP[backup.py]
```

| Fayl | Vazifasi |
| --- | --- |
| `run.py` | Ishga tushirish va asosiy aylanish |
| `bot.py` | Telegram muloqoti, eslatmalar, kunlik xabarlar |
| `web.py`, `webapp/` | API va ilova sahifasi |
| `storage.py` | Baza, takrorlanish qoidalari, savat |
| `ai.py`, `priority.py` | Gemini so‘rovlari va muhimlik |
| `content.py` | Kontent reja: bo‘limlar, oylik limit, jadval |
| `habits.py`, `insights.py`, `steps.py` | Odatlar, natijalar, qadamlar |
| `webpush.py`, `backup.py`, `telegram_api.py` | Telefon eslatmasi, zaxira, Telegram aloqasi |

### Muhim qarorlar

- **Kutubxonasiz.** Faqat Python standart kutubxonasi; Web Push shifrlashi uchun `cryptography`. Kichik serverda ham yengil ishlaydi.
- **Eslatma yo‘qolmasin.** Xabar *yuborilgandan keyin* belgilanadi. Aloqa uzilsa, keyingi aylanishda qayta ketadi. Buning narxi: dastur aynan o‘sha lahzada to‘xtasa, bitta eslatma ikki marta kelishi mumkin.
- **AI — yordamchi, tayanch emas.** Foydalanuvchi kutayotgan so‘rov 30 soniyadan (ovozli xabar 50 soniyadan) oshmaydi, javob tekshiriladi, xato bo‘lsa oddiy yo‘l ishlaydi.

### Xavfsizlik

- Telegram `initData` imzosi HMAC bilan tekshiriladi; brauzerga kirish bir martalik, 10 daqiqalik havola bilan.
- Seans va kirish kodlari bazada faqat xesh ko‘rinishida saqlanadi. Cookie: `HttpOnly`, `Secure`, `SameSite`.
- Qat’iy Content-Security-Policy, HSTS, `nosniff`; so‘rov hajmi va vaqti cheklangan.
- Token va kalitlar kodda ham, arxivda ham yo‘q: faqat muhit o‘zgaruvchilarida.

## Telegram’siz sinab ko‘rish

`python3 demo.py` — o‘ylab topilgan vazifalar bilan to‘ldirilgan ilovani brauzerda ochadi. Token ham, internet ham kerak emas.

## Ishga tushirish

Python 3.9 yoki yangirog‘i kerak.

1. [@BotFather](https://t.me/BotFather) da `/newbot` bilan bot yarating.
2. `python3 run.py` (macOS’da **Boshlash.command**) ni ishga tushirib, tokenni kiriting. U ekranda ko‘rinmaydi va `data/config.json` da saqlanadi.
3. Terminalda chiqqan havolani Telegram’da ochib **Start** bosing: shu hisob bot egasi bo‘ladi.

Kompyuterda ilova `http://127.0.0.1:8787` da ochiladi. Telegram ichida ochish uchun `https://` manzil kerak.

| O‘zgaruvchi | Ma’nosi |
| --- | --- |
| `BOT_TOKEN` | Bot tokeni (Secret) |
| `GEMINI_API_KEY` | AI uchun, ixtiyoriy (Secret) |
| `WEBAPP_URL` | Ilovaning `https://` manzili |
| `OWNER_ID` | Egasining Telegram raqami, ixtiyoriy |
| `REJAM_STEPS=0` | Qadamlar bo‘limini yashiradi |

### bot-hosting.net ga joylash

1. Python deployment yarating (kirish fayli `run.py`), `BOT_TOKEN` ni Secret qilib qo‘shing.
2. `./hosting_bundle.sh https://….apps.bot-hosting.cloud` — `dist/rejam_bot.zip` tayyor bo‘ladi. Birinchi marta kompyuterdagi vazifalarni ham ko‘chirish uchun `--with-data` qo‘shing. **Keyingi yangilanishlarda uni yozmang:** serverdagi vazifalar almashib ketadi.
3. Zipni **Files** ga yuklab, Extract va Start bosing. Bitta bot ikki joyda ishlay olmaydi: kompyuterdagisini to‘xtating.

`/healthz` bot aylanishi 10 daqiqadan ortiq to‘xtab qolsa 503 qaytaradi, shuning uchun tashqi kuzatuvga ulash mumkin.

### Zaxiradan tiklash

Botni to‘xtating, keyin: `python3 backup.py rejam-zaxira.json`. Faqat yetishmayotgan yozuvlar qo‘shiladi, borlariga tegilmaydi. Zaxirada shaxsiy vazifalar bor — boshqalarga bermang.

## Testlar

`./run_tests.sh` — hamma testlar parallel, internetsiz. GitHub’da har bir yuklashda Python 3.9 va 3.14 da ishlaydi.
