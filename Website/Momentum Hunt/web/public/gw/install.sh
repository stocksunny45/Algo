#!/usr/bin/env bash
# Momemtum Hunt - client order gateway installer
#
# Turns a FRESH Ubuntu/Debian VPS (rented in the client's own name) into that client's own OpenAlgo
# order gateway. Orders then leave from this server's IP - the static IP the client registers with
# their broker (SEBI rule: one static IP per client, shared only with immediate family).
#
# Run as root on the new VPS:
#   curl -fsSL https://momemtumhunt.com/gw/install.sh | bash -s -- --user thirupati
# Options:
#   --user NAME      login name for the gateway (letters/digits, default: admin)
#   --domain NAME    use your own domain (its DNS A record must already point to this server);
#                    default is <ip>.sslip.io, which needs no DNS work
# Takes about 5-10 minutes. Safe to read before running: it installs only Caddy (web server + free
# HTTPS certificate), OpenAlgo (open source, github.com/marketcalls/openalgo) and a firewall.
set -euo pipefail

OA_REPO="https://github.com/marketcalls/openalgo.git"
OA_REF="${OA_REF:-5a2b53c2239ddaed594c9231089ece33fd10f2d3}"   # the OpenAlgo version tested with the bot
OA_DIR=/opt/openalgo
SVC=openalgo
PORT=5000; WSPORT=8765; ZMQPORT=5555
GW_USER=admin
DOMAIN=""
SELFTEST=0          # maintainer test on the main server: own folder/ports, no system changes

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
note() { printf '    %s\n' "$*"; }
die()  { printf '\n\033[1;31mSTOPPED: %s\033[0m\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --user)     GW_USER="${2:-}"; shift 2 ;;
    --domain)   DOMAIN="${2:-}"; shift 2 ;;
    --selftest) SELFTEST=1; shift ;;
    *) die "unknown option: $1 (use --user NAME and optionally --domain NAME)" ;;
  esac
done
[[ "$GW_USER" =~ ^[A-Za-z][A-Za-z0-9]{2,19}$ ]] || die "--user must be 3-20 letters/digits, starting with a letter"
[ -z "$DOMAIN" ] || [[ "$DOMAIN" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] \
  || die "--domain looks wrong: $DOMAIN"

if [ "$SELFTEST" = 1 ]; then
  OA_DIR=/opt/mh-selftest; SVC=mh-selftest; PORT=5199; WSPORT=8899; ZMQPORT=5699
fi

[ "$(id -u)" = 0 ] || die "run this as root (type: sudo -i  then run the command again)"
command -v apt-get >/dev/null || die "this needs Ubuntu or Debian"
[ ! -e "$OA_DIR" ] || die "$OA_DIR already exists - the gateway is already installed on this server"

# ------------------------------------------------------------------ system basics
if [ "$SELFTEST" = 0 ]; then
  say "Preparing the server"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq git curl ca-certificates ufw python3 >/dev/null
  if ! apt-cache policy caddy 2>/dev/null | grep -q 'Candidate: [0-9]'; then
    note "adding the Caddy package source"
    apt-get install -y -qq debian-keyring debian-archive-keyring apt-transport-https gnupg >/dev/null
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq
  fi
  apt-get install -y -qq caddy >/dev/null
  timedatectl set-timezone Asia/Kolkata 2>/dev/null || true

  mem=$(awk '/^MemTotal:/{print int($2/1024)}' /proc/meminfo)
  swp=$(awk '/^SwapTotal:/{print int($2/1024)}' /proc/meminfo)
  if [ "$mem" -lt 1900 ] && [ "$swp" -lt 1000 ] && [ ! -e /swapfile ]; then
    note "small server ($mem MB memory): adding 2 GB swap"
    fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
    chmod 600 /swapfile; mkswap /swapfile >/dev/null; swapon /swapfile
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    sysctl -q vm.swappiness=10; echo 'vm.swappiness=10' > /etc/sysctl.d/90-mh-swap.conf
  fi
fi
for c in git curl python3 caddy; do command -v $c >/dev/null || die "$c is missing"; done

# ------------------------------------------------------------------ address
IP=$(curl -4 -fsS --max-time 8 https://api.ipify.org 2>/dev/null || curl -4 -fsS --max-time 8 https://ifconfig.me 2>/dev/null || true)
if ! [[ "$IP" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
  IP=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
fi
[[ "$IP" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "could not find this server's public IP"
HOST="${DOMAIN:-${IP//./-}.sslip.io}"
URL="https://$HOST"
note "server IP: $IP   gateway address: $URL"

# ------------------------------------------------------------------ OpenAlgo
say "Downloading OpenAlgo"
id openalgo >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin openalgo
git clone --quiet --filter=blob:none --no-checkout "$OA_REPO" "$OA_DIR"
git -C "$OA_DIR" -c advice.detachedHead=false checkout --quiet "$OA_REF"
mkdir -p "$OA_DIR"/tmp/numba_cache "$OA_DIR"/tmp/matplotlib "$OA_DIR"/db "$OA_DIR"/log

say "Installing Python and OpenAlgo's packages (the longest step, 3-6 minutes)"
export UV_INSTALL_DIR="$OA_DIR/.uv" UV_PYTHON_INSTALL_DIR="$OA_DIR/.uvpython" UV_CACHE_DIR="$OA_DIR/tmp/uvcache" \
       UV_NO_MODIFY_PATH=1 INSTALLER_NO_MODIFY_PATH=1
curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1 || die "could not download uv (Python installer)"
UV="$OA_DIR/.uv/uv"
[ -x "$UV" ] || die "uv was not installed"
"$UV" venv --quiet --python 3.12 "$OA_DIR/.venv"
VIRTUAL_ENV="$OA_DIR/.venv" "$UV" pip install --quiet -r "$OA_DIR/requirements-nginx.txt" 'gunicorn>=25.0,<26' eventlet \
  || die "package install failed"
rm -rf "$OA_DIR/tmp/uvcache"

say "Writing the settings (fresh secret keys)"
python3 - "$OA_DIR" "$URL" "$HOST" "$PORT" "$WSPORT" "$ZMQPORT" <<'PY'
import os, re, secrets, sys
d, url, host, port, wsport, zmq = sys.argv[1:7]
s = open(os.path.join(d, ".sample.env")).read()
for ph in set(re.findall(r"OPENALGO_PLACEHOLDER_[A-Z_]+", s)):
    s = s.replace(ph, secrets.token_hex(32))
subs = [
    (r"^BROKER_API_KEY *=.*", "BROKER_API_KEY = ''"),
    (r"^BROKER_API_SECRET *=.*", "BROKER_API_SECRET = ''"),
    (r"^BROKER_API_KEY_MARKET *=.*", "BROKER_API_KEY_MARKET = ''"),
    (r"^BROKER_API_SECRET_MARKET *=.*", "BROKER_API_SECRET_MARKET = ''"),
    (r"^REDIRECT_URL *=.*", "REDIRECT_URL = ''"),
    (r"^HOST_SERVER *=.*", f"HOST_SERVER = '{url}'"),
    (r"^FLASK_PORT *=.*", f"FLASK_PORT='{port}'"),
    (r"^WEBSOCKET_PORT *=.*", f"WEBSOCKET_PORT='{wsport}'"),
    (r"^WEBSOCKET_URL *=.*", f"WEBSOCKET_URL='wss://{host}/ws'"),
    (r"^ZMQ_PORT *=.*", f"ZMQ_PORT='{zmq}'"),
    (r"^TRUST_PROXY_HEADERS *=.*", "TRUST_PROXY_HEADERS = 'TRUE'"),
    (r"^FLASK_ENV *=.*", "FLASK_ENV='production'"),
    (r"^OPENALGO_UPDATE_CHECK *=.*", "OPENALGO_UPDATE_CHECK = 'False'"),
]
for a, b in subs:
    s, k = re.subn(a, b, s, flags=re.M)
    if k != 1:
        sys.exit(f"setting not found in .sample.env: {a}")
s = s.replace("http://127.0.0.1:5000", url)
s += "\n# orders only: no market-data streamer (saves memory)\nWEBSOCKET_PROXY_MODE='external'\n"
if "OPENALGO_PLACEHOLDER_" in s:
    sys.exit("a secret placeholder was left")
fd = os.open(os.path.join(d, ".env"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, s.encode()); os.close(fd)
PY
chown -R openalgo:openalgo "$OA_DIR"

say "Starting the gateway"
cat > "/etc/systemd/system/$SVC.service" <<UNIT
[Unit]
Description=OpenAlgo order gateway (Momemtum Hunt client server)
After=network.target

[Service]
User=openalgo
Group=openalgo
WorkingDirectory=$OA_DIR
Environment="HOME=$OA_DIR/tmp"
Environment="TMPDIR=$OA_DIR/tmp"
Environment="NUMBA_CACHE_DIR=$OA_DIR/tmp/numba_cache"
Environment="LLVMLITE_TMPDIR=$OA_DIR/tmp"
Environment="MPLCONFIGDIR=$OA_DIR/tmp/matplotlib"
Environment="OPENBLAS_NUM_THREADS=1"
Environment="OMP_NUM_THREADS=1"
Environment="MKL_NUM_THREADS=1"
Environment="NUMEXPR_NUM_THREADS=1"
Environment="NUMBA_NUM_THREADS=1"
ExecStart=$OA_DIR/.venv/bin/gunicorn --worker-class eventlet -w 1 --bind 127.0.0.1:$PORT --timeout 300 --log-level info app:app
Restart=always
RestartSec=5
TimeoutSec=300
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now "$SVC" >/dev/null 2>&1
up=0
for _ in $(seq 1 90); do
  if curl -fsS --max-time 3 -o /dev/null "http://127.0.0.1:$PORT/" 2>/dev/null; then up=1; break; fi
  sleep 2
done
[ "$up" = 1 ] || die "the gateway did not start - see: journalctl -u $SVC -n 50"

say "Creating the login"
PW=$(python3 -c 'import secrets
A="ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
while True:
    p="".join(secrets.choice(A) for _ in range(6))+"@"+"".join(secrets.choice(A) for _ in range(6))
    if any(c.isupper() for c in p) and any(c.islower() for c in p) and any(c.isdigit() for c in p): print(p); break')
res=$(printf '%s' "$PW" | runuser -u openalgo -- env HOME="$OA_DIR/tmp" "$OA_DIR/.venv/bin/python" -c '
import os, sys
os.chdir(sys.argv[1]); sys.path.insert(0, sys.argv[1])
from dotenv import load_dotenv
load_dotenv(os.path.join(sys.argv[1], ".env"), override=True)
from database.user_db import add_user, find_user_by_username
from database.auth_db import upsert_api_key
from blueprints.apikey import generate_api_key
if find_user_by_username() is not None:
    print("exists"); sys.exit(0)
pw = sys.stdin.read().strip()
if not add_user(sys.argv[2], "admin@momemtumhunt.com", pw, is_admin=True):
    print("failed"); sys.exit(1)
upsert_api_key(sys.argv[2], generate_api_key())
print("created")' "$OA_DIR" "$GW_USER" 2>/dev/null | tail -1) || true
[ "$res" = created ] || die "the login could not be created ($res)"

say "Web address with a free HTTPS certificate"
SITE="# Momemtum Hunt client order gateway
$HOST {
	reverse_proxy 127.0.0.1:$PORT
	header {
		Strict-Transport-Security \"max-age=31536000\"
		X-Frame-Options DENY
		X-Content-Type-Options nosniff
		-Server
	}
	log {
		output discard
	}
}
"
if [ "$SELFTEST" = 1 ]; then
  CF=/etc/caddy/gateways/zzselftest.caddy
  printf '%s' "$SITE" > "$CF"
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || { rm -f "$CF"; die "web server config check failed"; }
  systemctl reload caddy
else
  [ -f /etc/caddy/Caddyfile ] && cp -n /etc/caddy/Caddyfile /etc/caddy/Caddyfile.orig
  printf '%s' "$SITE" > /etc/caddy/Caddyfile
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || die "web server config check failed"
  systemctl enable caddy >/dev/null 2>&1
  systemctl restart caddy

  say "Firewall: allowing only SSH and the web address"
  for p in $( (sshd -T 2>/dev/null || true) | awk '/^port /{print $2}'); do ufw allow "$p/tcp" >/dev/null; done
  ufw allow 22/tcp >/dev/null
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
  ufw --force enable >/dev/null
fi

note "waiting for the certificate (up to 3 minutes)"
https_ok=0
for _ in $(seq 1 36); do
  if curl -fsS --max-time 5 -o /dev/null --resolve "$HOST:443:$IP" "$URL/" 2>/dev/null; then https_ok=1; break; fi
  sleep 5
done

cat > /root/mh-gateway.txt <<INFO
Momemtum Hunt client order gateway (installed $(date '+%Y-%m-%d %H:%M'))
Address:        $URL
Username:       $GW_USER   (password was shown once at install time)
Static IP:      $IP
Zerodha redirect URL: $URL/zerodha/callback
Fyers redirect URL:   $URL/fyers/callback
Service:        systemctl status $SVC   |   logs: journalctl -u $SVC -n 100
INFO
chmod 600 /root/mh-gateway.txt

printf '\n\033[1;32m=================== GATEWAY READY ===================\033[0m\n'
printf ' Address    : %s\n' "$URL"
printf ' Username   : %s\n' "$GW_USER"
printf ' Password   : %s   (keep it private; change it after the first login)\n' "$PW"
printf '\n Static IP for the broker app : %s\n' "$IP"
printf ' Redirect URL  Zerodha : %s/zerodha/callback\n' "$URL"
printf '               Fyers   : %s/fyers/callback\n' "$URL"
printf '\n Next: your dashboard -> Brokers -> the account -> "Own server": paste %s\n' "$URL"
printf '       then follow the guide there (broker app, broker login, API key, test).\n'
if [ "$https_ok" != 1 ]; then
  printf '\n\033[1;33m NOTE: HTTPS is not answering yet.\033[0m If %s does not open in a few minutes,\n' "$URL"
  printf ' open ports 80 and 443 in your VPS provider'"'"'s firewall / security group, then run: systemctl restart caddy\n'
fi
printf '\n (These details, except the password, are saved in /root/mh-gateway.txt)\n'
printf '\033[1;32m=====================================================\033[0m\n'
