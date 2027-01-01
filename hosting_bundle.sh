#!/bin/sh
# bot-hosting.net'ga yuklanadigan arxiv: ./hosting_bundle.sh https://xxxx.apps.bot-hosting.cloud
# Faqat kod kiradi. Kompyuterdagi bazani ham ko'chirish (birinchi joylash): ./hosting_bundle.sh URL --with-data
# Diqqat: --with-data serverdagi vazifalarni kompyuterdagilari bilan almashtiradi.
# Qadamlarsiz nusxa (sherik uchun): ./hosting_bundle.sh URL --no-steps
# Ommaviy bot (taklif bilan, kontent va qadamlarsiz): OWNER_ID=<egasining Telegram raqami> ./hosting_bundle.sh URL --public
# Token arxivga kirmaydi: u panelning Environment bo'limida BOT_TOKEN sifatida turadi.
set -eu
url="${1:-}"
case "$url" in https://*) ;; *) echo "Foydalanish: $0 https://domen" >&2; exit 1 ;; esac
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp -R main.py bot.py run.py storage.py telegram_api.py web.py webpush.py insights.py habits.py steps.py ai.py priority.py backup.py content.py requirements.txt webapp "$tmp/"
with_data=0; no_steps=0; public=0; out=rejam_bot
for arg in "$@"; do
  case "$arg" in --with-data) with_data=1 ;; --no-steps) no_steps=1 ;; --public) public=1; out=rejam_ommaviy ;; esac
done
if [ "$public" = 1 ]; then
  [ "$with_data" = 0 ] || { echo "--public va --with-data birga ishlatilmaydi: shaxsiy vazifalar ommaviy botga tushib qoladi" >&2; exit 1; }
  case "${OWNER_ID:-}" in ''|*[!0-9]*) echo "OWNER_ID kerak (bot egasining Telegram raqami)" >&2; exit 1 ;; esac
fi
if [ "$with_data" = 1 ] && [ -f data/rejam.sqlite3 ]; then
  # Vazifalar va bot egasi serverga ko'chadi (ishlab turgan baza ham izchil nusxalanadi).
  mkdir "$tmp/data"
  python3 -c "import sqlite3,sys; s=sqlite3.connect('file:data/rejam.sqlite3?mode=ro',uri=True); t=sqlite3.connect(sys.argv[1]); s.backup(t); t.close()" "$tmp/data/rejam.sqlite3"
fi
echo "WEBAPP_URL=$url" > "$tmp/.env"
[ "$no_steps" = 1 ] && echo "REJAM_STEPS=0" >> "$tmp/.env"
[ "$public" = 1 ] && printf 'REJAM_PUBLIC=1\nREJAM_STEPS=0\nREJAM_CONTENT=0\nOWNER_ID=%s\n' "$OWNER_ID" >> "$tmp/.env"
mkdir -p dist
rm -f "dist/$out.zip"
(cd "$tmp" && zip -qr "$OLDPWD/dist/$out.zip" .)
echo "Tayyor: dist/$out.zip"
