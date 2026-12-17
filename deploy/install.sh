#!/usr/bin/env bash
# Install or update TradePilot on a Linux server (no Docker).
#
# Supported: Ubuntu 22.04 / 24.04 or newer, Debian 12 / 13 (amd64 or arm64), run as root.
# Safe to run again: it keeps the existing .env, database, Telegram login and web password.
#
#   sudo ./deploy/install.sh                                   dashboard via SSH tunnel only
#   sudo ./deploy/install.sh --domain trade.example.com --email you@example.com
#                                                              public HTTPS + password
#
# What it sets up: PostgreSQL, Redis, nginx (from apt), Python 3.12+ in backend/.venv,
# Node.js 24 in .tools/ (only to build the dashboard), the database schema, one tenant, and
# systemd services: tradepilot-api, -worker, -monitor and -telegram (waits for a login).
set -euo pipefail

APP_USER=tradepilot
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$APP_DIR/backend"
FRONTEND="$APP_DIR/frontend"
TOOLS="$APP_DIR/.tools"
ENV_FILE="$BACKEND/.env"
DEPLOY_CONF=/etc/tradepilot/deploy.conf
HTPASSWD=/etc/nginx/tradepilot.htpasswd
NODE_DIST=https://nodejs.org/dist/latest-v24.x

log() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33mWARNING: %s\033[0m\n' "$*" >&2; }
die() { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }
as_app() { runuser -u "$APP_USER" -- "$@"; }
pg_query() { (cd /tmp && runuser -u postgres -- psql -tAc "$1"); }
env_get() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; }
env_set() {
    if grep -q "^$1=" "$ENV_FILE"; then
        sed -i "s|^$1=.*|$1=$2|" "$ENV_FILE"
    else
        printf '%s=%s\n' "$1" "$2" >>"$ENV_FILE"
    fi
}

# --- options ----------------------------------------------------------------------------
DOMAIN=""
EMAIL=""
if [[ -f $DEPLOY_CONF ]]; then
    # shellcheck source=/dev/null
    source "$DEPLOY_CONF"
fi
while [[ $# -gt 0 ]]; do
    case "$1" in
        --domain) DOMAIN="${2:?--domain needs a value}"; shift 2 ;;
        --email) EMAIL="${2:?--email needs a value}"; shift 2 ;;
        --private) DOMAIN=""; EMAIL=""; shift ;;
        -h | --help) sed -n '2,15p' "$0"; exit 0 ;;
        *) die "unknown option: $1 (see --help)" ;;
    esac
done
if [[ -n $DOMAIN && -z $EMAIL ]]; then
    die "--domain needs --email too (Let's Encrypt sends certificate expiry notices there)"
fi
if [[ -n $DOMAIN && ! $DOMAIN =~ ^[A-Za-z0-9.-]+$ ]]; then
    die "invalid domain: $DOMAIN"
fi

# --- preflight --------------------------------------------------------------------------
[[ $EUID -eq 0 ]] || die "run as root: sudo $0 $*"
command -v apt-get >/dev/null || die "only Debian/Ubuntu (apt) is supported"
command -v systemctl >/dev/null || die "systemd is required"
case "$APP_DIR" in
    /home/* | /root/*) die "the services cannot read files under /home or /root.
Move the code, e.g.:  sudo mv '$APP_DIR' /opt/tradepilot  and run /opt/tradepilot/deploy/install.sh" ;;
esac
case "$(uname -m)" in
    x86_64) NODE_ARCH=x64 ;;
    aarch64) NODE_ARCH=arm64 ;;
    *) die "unsupported CPU architecture: $(uname -m)" ;;
esac
mem_kb=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
swap_kb=$(awk '/SwapTotal/ {print $2}' /proc/meminfo)
if ((mem_kb + swap_kb < 1800000)); then
    warn "less than ~2 GB of RAM+swap: building the dashboard may fail. Add swap first:
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile"
fi

# --- system packages --------------------------------------------------------------------
log "Installing system packages (PostgreSQL, Redis, nginx)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates curl git openssl xz-utils \
    postgresql redis-server nginx python3 python3-venv
if [[ -n $DOMAIN ]]; then
    apt-get install -y -q certbot python3-certbot-nginx
fi
systemctl enable --now postgresql redis-server nginx

if ! id "$APP_USER" >/dev/null 2>&1; then
    log "Creating system user $APP_USER"
    useradd --system --home-dir "$APP_DIR" --no-create-home --shell /usr/sbin/nologin "$APP_USER"
fi

# --- Python -----------------------------------------------------------------------------
py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; }
mkdir -p "$TOOLS"
if [[ ! -x $BACKEND/.venv/bin/python ]] || ! py_ok "$BACKEND/.venv/bin/python"; then
    rm -rf "$BACKEND/.venv"
    if py_ok python3; then
        log "Creating the Python virtualenv with $(python3 --version)"
        python3 -m venv "$BACKEND/.venv"
    else
        # Older distro (Ubuntu 22.04, Debian 12): get Python 3.12 with uv, stored in .tools/
        # so the service user can read it.
        log "System Python is older than 3.12: installing Python 3.12 with uv"
        export UV_INSTALL_DIR="$TOOLS/uv" UV_PYTHON_INSTALL_DIR="$TOOLS/python"
        if [[ ! -x $TOOLS/uv/uv ]]; then
            curl -LsSf https://astral.sh/uv/install.sh | env INSTALLER_NO_MODIFY_PATH=1 sh
        fi
        "$TOOLS/uv/uv" python install 3.12
        "$TOOLS/uv/uv" venv --seed --python 3.12 "$BACKEND/.venv"
    fi
fi
log "Installing backend dependencies"
"$BACKEND/.venv/bin/python" -m pip install -q --upgrade pip
"$BACKEND/.venv/bin/python" -m pip install -q -e "$BACKEND"

# --- configuration and database ---------------------------------------------------------
if [[ ! -f $ENV_FILE ]]; then
    log "Creating $ENV_FILE and the database user"
    db_pass=$(openssl rand -hex 24)
    cp "$APP_DIR/.env.example" "$ENV_FILE"
    env_set APP_ENV production
    env_set DATABASE_URL "postgresql+psycopg://tradepilot:${db_pass}@127.0.0.1:5432/tradepilot"
    env_set REDIS_URL "redis://127.0.0.1:6379/0"
    if [[ $(pg_query "SELECT 1 FROM pg_roles WHERE rolname='tradepilot'") == 1 ]]; then
        (cd /tmp && runuser -u postgres -- psql -q -c \
            "ALTER ROLE tradepilot WITH LOGIN PASSWORD '${db_pass}'")
    else
        (cd /tmp && runuser -u postgres -- psql -q -c \
            "CREATE ROLE tradepilot WITH LOGIN PASSWORD '${db_pass}'")
    fi
fi
if [[ $(pg_query "SELECT 1 FROM pg_database WHERE datname='tradepilot'") != 1 ]]; then
    (cd /tmp && runuser -u postgres -- createdb -O tradepilot tradepilot)
fi
# Secrets: root writes, the service user reads, nobody else.
chown root:"$APP_USER" "$ENV_FILE"
chmod 640 "$ENV_FILE"
install -d -o "$APP_USER" -g "$APP_USER" -m 700 "$BACKEND/.secrets"
# Encrypts the API keys and Telegram login entered on the dashboard. Kept across updates:
# a new key would make the stored credentials unreadable.
if [[ ! -f $BACKEND/.secrets/secrets.key ]]; then
    as_app "$BACKEND/.venv/bin/python" -c \
        'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())' \
        >"$BACKEND/.secrets/secrets.key"
    chown "$APP_USER:$APP_USER" "$BACKEND/.secrets/secrets.key"
    chmod 600 "$BACKEND/.secrets/secrets.key"
fi

log "Applying database migrations"
(cd "$BACKEND" && as_app .venv/bin/alembic upgrade head)

if [[ -z $(env_get TELEGRAM_TENANT_ID) ]]; then
    log "Creating your tenant"
    tenant_id=$(cd "$BACKEND" && as_app .venv/bin/python -m app.cli add-tenant "Desk saya" | tail -n 1)
    env_set TELEGRAM_TENANT_ID "$tenant_id"
fi
TENANT_ID=$(env_get TELEGRAM_TENANT_ID)

# --- dashboard build --------------------------------------------------------------------
node_ok() {
    [[ -x $TOOLS/node/bin/node ]] &&
        "$TOOLS/node/bin/node" -e 'const [a,b]=process.versions.node.split(".").map(Number);
            process.exit(a > 24 || (a === 24 && b >= 15) ? 0 : 1)'
}
if ! node_ok; then
    log "Downloading Node.js 24 (only used to build the dashboard)"
    tmp=$(mktemp -d)
    curl -fsSLo "$tmp/SHASUMS256.txt" "$NODE_DIST/SHASUMS256.txt"
    tarball=$(awk -v a="linux-$NODE_ARCH.tar.xz" '$2 ~ a"$" {print $2}' "$tmp/SHASUMS256.txt")
    [[ -n $tarball ]] || die "could not find a Node.js build for linux-$NODE_ARCH"
    curl -fsSLo "$tmp/$tarball" "$NODE_DIST/$tarball"
    (cd "$tmp" && grep " $tarball\$" SHASUMS256.txt | sha256sum -c --quiet -)
    rm -rf "$TOOLS/node"
    mkdir -p "$TOOLS/node"
    tar -xJf "$tmp/$tarball" -C "$TOOLS/node" --strip-components=1
    rm -rf "$tmp"
fi
log "Building the dashboard"
(
    cd "$FRONTEND"
    export PATH="$TOOLS/node/bin:$PATH" NG_CLI_ANALYTICS=false CI=true
    npm ci --no-audit --no-fund --loglevel=error
    npx ng build --configuration production
)
[[ -f $FRONTEND/dist/frontend/browser/index.html ]] || die "dashboard build produced no index.html"

# --- systemd ----------------------------------------------------------------------------
log "Installing systemd services"
for unit in "$APP_DIR"/deploy/systemd/*; do
    sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@APP_USER@|$APP_USER|g" "$unit" \
        >"/etc/systemd/system/$(basename "$unit")"
done
systemctl daemon-reload
# The listener waits until Telegram is logged in (dashboard > Koneksi) and then connects.
systemctl enable tradepilot.target tradepilot-api tradepilot-worker tradepilot-monitor \
    tradepilot-telegram
systemctl restart tradepilot-api tradepilot-worker tradepilot-monitor tradepilot-telegram
session_file="$BACKEND/$(env_get TELEGRAM_SESSION_NAME).session"

# --- admin command ----------------------------------------------------------------------
sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@APP_USER@|$APP_USER|g" \
    "$APP_DIR/deploy/tradepilot" >/usr/local/bin/tradepilot
chmod 755 /usr/local/bin/tradepilot

# --- nginx ------------------------------------------------------------------------------
log "Configuring nginx"
mkdir -p /etc/tradepilot
printf 'DOMAIN=%q\nEMAIL=%q\n' "$DOMAIN" "$EMAIL" >"$DEPLOY_CONF"
web_password=""
if [[ -n $DOMAIN ]]; then
    if [[ ! -s $HTPASSWD ]]; then
        web_password=$(openssl rand -base64 18 | tr -d '/+=')
        printf 'admin:%s\n' "$(openssl passwd -apr1 "$web_password")" >"$HTPASSWD"
    fi
    chown root:www-data "$HTPASSWD"
    chmod 640 "$HTPASSWD"
    sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@DOMAIN@|$DOMAIN|g" \
        "$APP_DIR/deploy/nginx/tradepilot-public.conf" >/etc/nginx/sites-available/tradepilot
else
    sed -e "s|@APP_DIR@|$APP_DIR|g" \
        "$APP_DIR/deploy/nginx/tradepilot-private.conf" >/etc/nginx/sites-available/tradepilot
fi
ln -sf /etc/nginx/sites-available/tradepilot /etc/nginx/sites-enabled/tradepilot
nginx -t
systemctl reload nginx
if [[ -n $DOMAIN ]]; then
    if command -v ufw >/dev/null && [[ $(ufw status) == *"Status: active"* ]]; then
        ufw allow 'Nginx Full' >/dev/null
    fi
    log "Getting an HTTPS certificate for $DOMAIN"
    certbot --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --non-interactive \
        --redirect --keep-until-expiring ||
        warn "certbot failed. Check that $DOMAIN points to this server, then run: tradepilot update"
fi

# --- check ------------------------------------------------------------------------------
log "Checking the API"
for _ in $(seq 1 20); do
    if curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
curl -fsS http://127.0.0.1:8000/health >/dev/null || die "API is not answering: journalctl -u tradepilot-api -n 50"

cat <<EOF

TradePilot is running (paper trading only).

  Tenant ID (paste it in the dashboard):  $TENANT_ID
EOF
if [[ -n $DOMAIN ]]; then
    echo "  Dashboard:  https://$DOMAIN   (user: admin)"
    if [[ -n $web_password ]]; then
        echo "  Password:   $web_password   <- shown only once; change it with: tradepilot web-password"
    fi
else
    cat <<EOF
  Dashboard:  only on this server. From your computer run
                ssh -L 8080:127.0.0.1:8080 <user>@<this-server>
              and open http://localhost:8080
EOF
fi
if [[ ! -f $session_file ]]; then
    cat <<EOF

Next, connect Telegram: open the dashboard, page "Koneksi", and enter your API ID,
API Hash, phone number and login code there. (In a terminal instead: tradepilot config,
then tradepilot telegram-login.)
EOF
fi
echo
echo "Other commands: tradepilot help"
