#!/bin/sh
# Ship the app to the Jetson and restart it: ./scripts/deploy-jetson.sh   (from app/)
# The Jetson serves both the API and the built web app; Vercel only forwards to it.
set -e
HOST=${JETSON:-nabd@192.168.68.105}
cd "$(dirname "$0")/.."
(cd web && npm run build >/dev/null)
rsync -az --delete --rsync-path="sudo rsync" \
  --exclude .git --exclude .venv --exclude .vercel --exclude '.env*' --exclude __pycache__ --exclude '*.db' \
  --exclude android --exclude tests --exclude 'test_*.py' --exclude docs --exclude loader --exclude 'web/node_modules' \
  --exclude backup --exclude live --exclude '*.md' \
  ./ "$HOST:/opt/expense/"
ssh "$HOST" 'sudo chown -R root:expense /opt/expense && sudo chmod -R u=rwX,g=rX,o= /opt/expense && sudo systemctl restart expense-api && sleep 2 && systemctl is-active expense-api && curl -s -o /dev/null -w "local check: %{http_code}\n" http://127.0.0.1:8090/'
