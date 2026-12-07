# One-time Jetson setup (safe to re-run). Run on the Jetson: sudo bash setup.sh
# Expects /etc/expense/env with DATABASE_URL (local Postgres) already in place.
set -e
id expense >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin expense
install -d -m 755 /opt/expense
chown root:expense /etc/expense /etc/expense/env
chmod 750 /etc/expense
chmod 640 /etc/expense/env
grep -q '^PUBLIC_URL=' /etc/expense/env || echo 'PUBLIC_URL=https://expense.sawariee.com' >> /etc/expense/env

# Python deps, same pins as pyproject.toml, plus gunicorn to serve the WSGI app
apt-get install -y -q python3-venv >/dev/null
[ -x /opt/expense/.venv/bin/pip ] || { rm -rf /opt/expense/.venv; python3 -m venv /opt/expense/.venv; }
/opt/expense/.venv/bin/pip install -q --upgrade pip
/opt/expense/.venv/bin/pip install -q pg8000==1.31.2 scramp==1.4.17 tzdata openpyxl==3.1.5 xlrd==2.0.1 pypdf==6.17.0 cryptography==50.0.1 gunicorn

install -m 644 "$(dirname "$0")/expense-api.service" /etc/systemd/system/expense-api.service
systemctl daemon-reload
systemctl enable expense-api >/dev/null

# Firewall: nothing comes in from the internet. SSH and Nabd (80/443) from the home LAN only, SSH over Tailscale.
apt-get install -y -q ufw >/dev/null
ufw --force reset >/dev/null
ufw default deny incoming
ufw default allow outgoing
ufw allow from 192.168.68.0/24 to any port 22 proto tcp
ufw allow from 192.168.68.0/24 to any port 80,443 proto tcp
ufw allow in on tailscale0 to any port 22 proto tcp
ufw --force enable
ufw status verbose

# Tailscale (official apt repo); sign-in and Funnel are separate steps
if ! command -v tailscale >/dev/null; then
  . /etc/os-release
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/$VERSION_CODENAME.noarmor.gpg" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/$VERSION_CODENAME.tailscale-keyring.list" -o /etc/apt/sources.list.d/tailscale.list
  apt-get update -q >/dev/null
  apt-get install -y -q tailscale >/dev/null
fi
systemctl enable --now tailscaled >/dev/null
echo setup-done
