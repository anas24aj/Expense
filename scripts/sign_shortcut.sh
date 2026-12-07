#!/bin/sh
# Run on a Mac (macOS 12+, signed in to iCloud): only a Mac can sign an iOS Shortcut.
#
#   scripts/sign_shortcut.sh            the generic Shortcut (no key; asks for the setup) into web/public. Commit it.
#   scripts/sign_shortcut.sh slots 10   10 Shortcuts, each with its own new key built in, straight to the Jetson's stock.
#                                       Each "Install this iPhone" tap uses one; the app falls back to the generic one
#                                       (copy + paste) when the stock is empty. Keys exist only inside the signed files
#                                       and as hashes; nothing is printed or kept on the Mac.
set -eu
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if [ "${1:-}" = slots ]; then
  n="${2:-10}"
  host="${JETSON:-nabd@192.168.68.105}"
  url="${PUBLIC_URL:-https://expense-jetson.tailf2061f.ts.net}/api/ingest/sms/batch"  # the Funnel host vercel.json forwards to
  mkdir "$tmp/out"
  i=0
  while [ "$i" -lt "$n" ]; do
    id="$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
    URL="$url" python3 - "$tmp/setup" "$tmp/out/$id.sha" <<'EOF'
import hashlib, json, os, secrets, sys
key = secrets.token_urlsafe(32)
open(sys.argv[1], 'w').write(json.dumps({'url': os.environ['URL'], 'key': key}))
open(sys.argv[2], 'w').write(hashlib.sha256(key.encode()).hexdigest())  # the server stores only this, as auth.sha does
EOF
    python3 scripts/make_shortcut.py "$tmp/u.shortcut" --setup-from "$tmp/setup" >/dev/null
    shortcuts sign --mode anyone --input "$tmp/u.shortcut" --output "$tmp/out/$id.shortcut"
    rm -f "$tmp/setup" "$tmp/u.shortcut"
    i=$((i + 1))
  done
  # /var/lib/expense is the service's StateDirectory (its only writable place under ProtectSystem=strict)
  rsync -a --rsync-path="sudo mkdir -p /var/lib/expense/shortcuts && sudo rsync" "$tmp/out/" "$host:/var/lib/expense/shortcuts/"
  ssh "$host" 'sudo chown -R expense:expense /var/lib/expense/shortcuts && sudo chmod 700 /var/lib/expense/shortcuts && sudo chmod 600 /var/lib/expense/shortcuts/* && echo "slots in stock: $(sudo ls /var/lib/expense/shortcuts | grep -c "\.shortcut$")"'
  exit 0
fi

python3 scripts/make_shortcut.py "$tmp/Ledger SMS.shortcut" >/dev/null
shortcuts sign --mode anyone --input "$tmp/Ledger SMS.shortcut" --output web/public/ledger-sms.shortcut
chmod 644 web/public/ledger-sms.shortcut  # signed output is 600; Vercel uploads the mode and then never serves it
echo "Signed: web/public/ledger-sms.shortcut. Commit and deploy."
