#!/bin/zsh
cd "${0:A:h}" || exit 1
python3 run.py
printf '\nOynani yopish uchun Enter bosing.'
read -r
