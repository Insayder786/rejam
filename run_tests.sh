#!/bin/sh
# Hamma testlar parallel: har bir fayl alohida jarayonda. Bittasi yiqilsa, chiqish kodi 1.
cd "$(dirname "$0")"
py=python3; [ -x .venv/bin/python ] && py=.venv/bin/python
export PYTHONPATH="$PWD:$PWD/tests"
out=$(mktemp -d); trap 'rm -rf "$out"' EXIT
for f in tests/test_*.py; do
  m=$(basename "$f" .py); ( "$py" -m unittest "$m" > "$out/$m" 2>&1 || touch "$out/$m.failed" ) &
done
wait
for f in "$out"/test_*; do case "$f" in *.failed) ;; *)
  if [ -e "$f.failed" ]; then echo "XATO: $(basename "$f")"; cat "$f"; else echo "ok  $(basename "$f")  $(grep '^Ran' "$f")"; fi ;; esac; done
! ls "$out"/*.failed >/dev/null 2>&1
