#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# -ne 1 ]]; then echo "用法：bash start-mac.sh <Mac的區域網路IP>"; exit 1; fi
if [[ ${#SHENGXU_TOKEN:-0} -lt 16 ]]; then echo '請先設定至少16字元的 SHENGXU_TOKEN'; exit 1; fi
command -v mkcert >/dev/null || { echo '需要 mkcert：brew install mkcert'; exit 1; }
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p .local-cert
mkcert -install
mkcert -cert-file .local-cert/server.pem -key-file .local-cert/server-key.pem "$1" localhost 127.0.0.1
printf '\niPhone 開啟：https://%s:8765\n' "$1"
printf 'iPhone 須先安裝並信任 mkcert 根憑證；根憑證位置：%s/rootCA.pem\n\n' "$(mkcert -CAROOT)"
exec .venv/bin/python -m uvicorn server.app:app --host 0.0.0.0 --port 8765 --ssl-certfile .local-cert/server.pem --ssl-keyfile .local-cert/server-key.pem
