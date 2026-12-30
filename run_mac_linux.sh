#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if [ -f .env ]; then set -a; source .env; set +a; fi
python -m uvicorn app:app --host 127.0.0.1 --port 8000
