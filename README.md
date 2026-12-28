# Rejam — a personal planner that lives in Telegram

**English** · [O‘zbekcha](README.uz.md)

One planner, three ways in: a Telegram bot, a Telegram Mini App and an installable web app (PWA), all sharing one database. You write or say *“doctor tomorrow at 9”* and it becomes a dated, prioritised task with a reminder. The interface is in Uzbek.

It is built for a single owner and runs in production on a server with 256 MB of memory.

<p>
  <img src="docs/home.jpg" width="24%" alt="Home screen: weekly score, quick add and today's tasks sorted by priority">
  <img src="docs/upcoming.jpg" width="24%" alt="Upcoming tasks grouped by day">
  <img src="docs/habits.jpg" width="24%" alt="Habits: 30-day completion rate and weekly growth chart">
  <img src="docs/results-dark.jpg" width="24%" alt="Weekly results and advice in dark mode">
</p>

*Screenshots use made-up data from `demo.py`.*

## Try it in a minute

No Telegram account, token or internet connection needed:

```sh
python3 demo.py
```

Open the printed link in Chrome or Firefox. The demo database is temporary and disappears when you stop it.

## What it does

- **Fast capture.** Free text or a voice message; AI extracts category, date, time, repeat rule and priority. Without AI the bot falls back to a short guided dialogue.
- **Reminders that persist.** On time, then after 2 and 6 hours, with snooze and quiet hours, delivered to Telegram and by Web Push.
- **Content plan.** A section per brand or channel, each with a monthly target shown as a segmented ring. An idea holds a note, the script itself and a link, and moves from script to filmed to posted. Falling behind the monthly pace lowers the weekly score and triggers one midday reminder.
- **Habits.** Daily, weekdays, every other day, weekly, chosen weekdays or monthly, with streaks, an 8-week heatmap and a growth chart.
- **Daily rhythm.** A morning plan with three suggested priorities and an evening review, at hours you choose.
- **Undo, search, upcoming view, archive** and read-only offline access.
- **Apple Health steps** through an iPhone Shortcut (optional).
- **Backups.** Automatic daily copies plus a JSON export on demand.

## How it is built

```mermaid
flowchart LR
  TG[Telegram] -- long polling --> BOT[bot.py]
  APP[Mini App / PWA] -- HTTPS --> WEB[web.py]
  IOS[iPhone Shortcuts] -- steps --> WEB
  BOT --> DB[(SQLite)]
  WEB --> DB
  BOT & WEB --> AI[ai.py → Gemini]
  BOT --> PUSH[webpush.py → phone]
  DB --> BACKUP[backup.py]
```

| File | Responsibility |
| --- | --- |
| `run.py` | Start-up and main loop |
| `bot.py` | Telegram conversation, reminders, daily digests |
| `web.py`, `webapp/` | HTTP API and the app itself (one page, no build step) |
| `storage.py` | Schema, migrations, repeat rules, trash |
| `ai.py`, `priority.py` | Gemini requests, answer validation, prioritisation |
| `content.py` | Content plan: sections, monthly targets, pace |
| `habits.py`, `insights.py`, `steps.py` | Habit statistics, weekly score, steps |
| `webpush.py`, `backup.py`, `telegram_api.py` | Web Push encryption, backups, Telegram client |

### Decisions and trade-offs

- **Standard library first.** The only dependency is `cryptography`, for Web Push. That keeps the footprint and the upgrade work small, at the price of writing a thin HTTP layer by hand.
- **A duplicate reminder beats a lost one.** A reminder is marked as sent only *after* delivery. If the process dies at exactly that moment, one message may arrive twice.
- **AI assists, it is never required.** Interactive requests have a hard time budget (30 s for text, 50 s for voice), a second model as fallback, and every answer is validated before it touches the database.
- **SQLite in WAL mode.** One owner and one server do not need a database service.

### Security

- Telegram `initData` is verified with HMAC; browsers sign in with a one-time link that expires in 10 minutes.
- Session and login tokens are stored only as hashes; cookies are `HttpOnly`, `Secure` and `SameSite`.
- Content-Security-Policy with script hashes, HSTS, `nosniff`, and limits on request size and time.
- Secrets live in environment variables or in a local, git-ignored config file.

## Run your own

Python 3.9 or newer.

1. Create a bot with [@BotFather](https://t.me/BotFather).
2. Run `python3 run.py` and paste the token when asked (it is not echoed).
3. Open the printed link in Telegram and press **Start**; that account becomes the owner.

| Variable | Meaning |
| --- | --- |
| `BOT_TOKEN` | Bot token |
| `GEMINI_API_KEY` | Enables AI features (optional) |
| `WEBAPP_URL` | Public `https://` address, needed for the Mini App and push |
| `OWNER_ID` | Owner's Telegram id (optional) |
| `REJAM_STEPS=0` | Hides the steps feature |

Hosting and restore steps are in the [Uzbek README](README.uz.md).

## Tests

```sh
pip install -r requirements.txt
./run_tests.sh
```

The suite runs offline, one process per file. GitHub Actions runs it with `ruff` on Python 3.9 and 3.14.

## Not there yet

Notes and subtasks, a month calendar, offline editing, and more than one user per server.
