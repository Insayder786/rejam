"""Hosting uchun kirish fayli: panel yiqilgan ilovani qayta ishga tushirmaydi, shuni shu yerda qilamiz."""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent

if __name__ == '__main__':
    while True:
        code = subprocess.call([sys.executable, '-u', str(ROOT / 'run.py')], cwd=str(ROOT))
        print('Bot to‘xtadi (kod %s). 15 soniyadan keyin qayta ishga tushadi.' % code, flush=True)
        time.sleep(15)
