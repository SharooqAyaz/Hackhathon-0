#!/usr/bin/env bash
# =============================================================================
# cloud_setup.sh — AI Employee Cloud VM Setup (Step 5)
#
# Installs and configures on a fresh Ubuntu 22.04 / 24.04 VM:
#   - PostgreSQL 15 (Odoo database backend)
#   - Odoo 17 Community Edition
#   - Nginx (reverse proxy)
#   - Certbot + Let's Encrypt (HTTPS / SSL)
#   - Odoo daily pg_dump backup cron
#   - AI Employee vault (Python deps + PM2 process manager)
#
# Usage:
#   chmod +x cloud_setup.sh
#   sudo ./cloud_setup.sh --domain yourdomain.com --email admin@yourdomain.com
#
# After running this script:
#   1. Edit /etc/odoo/odoo.conf — set admin_passwd to a strong password
#   2. Edit AI_Employee_Vault/.env.odoo — set ODOO_MODE=cloud + ODOO_URL
#   3. Run: python security_guard.py --install-hook
#   4. Run: pm2 start ecosystem.config.js && pm2 save
# =============================================================================
set -euo pipefail

# ── Parse arguments ───────────────────────────────────────────────────────────
DOMAIN=""
EMAIL=""
VAULT_DIR="/opt/ai-vault"
ODOO_VERSION="17.0"
ODOO_USER="odoo"
ODOO_DB="odoo_ai"
BACKUP_DIR="/var/backups/odoo"
BACKUP_KEEP_DAYS=30

while [[ $# -gt 0 ]]; do
    case "$1" in
        --domain)  DOMAIN="$2";  shift 2 ;;
        --email)   EMAIL="$2";   shift 2 ;;
        --vault)   VAULT_DIR="$2"; shift 2 ;;
        *) echo "Unknown option: $1"; exit 1 ;;
    esac
done

if [[ -z "$DOMAIN" || -z "$EMAIL" ]]; then
    echo "Usage: $0 --domain yourdomain.com --email admin@yourdomain.com"
    exit 1
fi

echo "=================================================="
echo "AI Employee Cloud VM Setup"
echo "Domain : $DOMAIN"
echo "Email  : $EMAIL"
echo "Vault  : $VAULT_DIR"
echo "=================================================="

# ── 1. System update ──────────────────────────────────────────────────────────
echo "[1/9] Updating system packages..."
apt-get update -qq
apt-get upgrade -y -qq

# ── 2. Install dependencies ───────────────────────────────────────────────────
echo "[2/9] Installing dependencies..."
apt-get install -y -qq \
    curl wget git unzip build-essential \
    python3 python3-pip python3-venv python3-dev \
    nginx certbot python3-certbot-nginx \
    postgresql postgresql-client \
    libpq-dev libldap2-dev libsasl2-dev \
    nodejs npm

# Install PM2 globally for process management
npm install -g pm2

# ── 3. PostgreSQL setup ───────────────────────────────────────────────────────
echo "[3/9] Configuring PostgreSQL..."
systemctl enable postgresql
systemctl start postgresql

# Create odoo system user and postgres role
id -u "$ODOO_USER" &>/dev/null || useradd -m -d /var/lib/odoo -U -r -s /bin/bash "$ODOO_USER"
su - postgres -c "psql -c \"CREATE ROLE $ODOO_USER WITH CREATEDB LOGIN PASSWORD 'odoo_local_only';\"" 2>/dev/null || true
su - postgres -c "psql -c \"CREATE DATABASE $ODOO_DB OWNER $ODOO_USER;\"" 2>/dev/null || true

# ── 4. Install Odoo 17 ────────────────────────────────────────────────────────
echo "[4/9] Installing Odoo $ODOO_VERSION..."

# Odoo APT repository
wget -O - https://nightly.odoo.com/odoo.key | apt-key add - 2>/dev/null
echo "deb http://nightly.odoo.com/$ODOO_VERSION/nightly/deb/ ./" \
    > /etc/apt/sources.list.d/odoo.list
apt-get update -qq
apt-get install -y -qq odoo

# Write Odoo configuration
cat > /etc/odoo/odoo.conf << ODOOCONF
[options]
admin_passwd = CHANGE_ME_BEFORE_FIRST_LOGIN
db_host = False
db_port = False
db_user = $ODOO_USER
db_password = odoo_local_only
dbfilter = ^$ODOO_DB$
xmlrpc_interface = 127.0.0.1
xmlrpc_port = 8069
logfile = /var/log/odoo/odoo.log
logrotate = True
log_level = warn
workers = 2
ODOOCONF

chown odoo:odoo /etc/odoo/odoo.conf
chmod 640 /etc/odoo/odoo.conf

systemctl enable odoo
systemctl start odoo
echo "    Odoo running on 127.0.0.1:8069 (not yet public — Nginx will proxy)"

# ── 5. Nginx + SSL (Let's Encrypt) ───────────────────────────────────────────
echo "[5/9] Configuring Nginx + Let's Encrypt for $DOMAIN..."

# Copy site config (generated in nginx_odoo.conf)
NGINX_CONF="/etc/nginx/sites-available/odoo"
cp "$(dirname "$0")/nginx_odoo.conf" "$NGINX_CONF"
sed -i "s/YOUR_DOMAIN/$DOMAIN/g" "$NGINX_CONF"

ln -sf "$NGINX_CONF" /etc/nginx/sites-enabled/odoo
rm -f /etc/nginx/sites-enabled/default

nginx -t
systemctl reload nginx

# Obtain Let's Encrypt certificate
certbot --nginx \
    --non-interactive \
    --agree-tos \
    --email "$EMAIL" \
    -d "$DOMAIN"

# Auto-renew cron (certbot installs its own, but add a safety net)
(crontab -l 2>/dev/null; echo "0 3 * * * certbot renew --quiet && systemctl reload nginx") \
    | sort -u | crontab -

echo "    HTTPS live at https://$DOMAIN"

# ── 6. Backup cron ───────────────────────────────────────────────────────────
echo "[6/9] Setting up daily PostgreSQL backups..."
mkdir -p "$BACKUP_DIR"
chown "$ODOO_USER:$ODOO_USER" "$BACKUP_DIR"

cp "$(dirname "$0")/backup_odoo.sh" /usr/local/bin/backup_odoo.sh
chmod +x /usr/local/bin/backup_odoo.sh
sed -i "s|__BACKUP_DIR__|$BACKUP_DIR|g" /usr/local/bin/backup_odoo.sh
sed -i "s|__ODOO_DB__|$ODOO_DB|g" /usr/local/bin/backup_odoo.sh
sed -i "s|__KEEP_DAYS__|$BACKUP_KEEP_DAYS|g" /usr/local/bin/backup_odoo.sh

# Add daily backup cron at 02:00
(crontab -l 2>/dev/null; echo "0 2 * * * /usr/local/bin/backup_odoo.sh >> /var/log/odoo/backup.log 2>&1") \
    | sort -u | crontab -
echo "    Daily pg_dump at 02:00 → $BACKUP_DIR"

# ── 7. AI Employee vault setup ───────────────────────────────────────────────
echo "[7/9] Setting up AI Employee vault at $VAULT_DIR..."

if [[ ! -d "$VAULT_DIR/.git" ]]; then
    echo "    NOTICE: Vault not yet cloned."
    echo "    Run: git clone https://github.com/YOUR_ORG/ai-vault-private.git $VAULT_DIR"
    echo "    Then re-run this script from step 7 or manually run the vault setup."
else
    cd "$VAULT_DIR"
    python3 -m venv .venv
    .venv/bin/pip install -q -r requirements.txt
    echo "    Python deps installed"
fi

# ── 8. Cloud .env.odoo template ──────────────────────────────────────────────
echo "[8/9] Writing cloud .env.odoo template..."
ENV_TARGET="$VAULT_DIR/.env.odoo"
if [[ ! -f "$ENV_TARGET" ]]; then
    cat > "$ENV_TARGET" << ENVFILE
# Cloud Odoo credentials — NEVER commit this file
# ================================================
# ODOO_MODE=cloud restricts the cloud agent to create_invoice and
# get_balance only.  post_invoice is blocked on the cloud VM.
ODOO_URL=https://${DOMAIN}
ODOO_DB=${ODOO_DB}
ODOO_USER=admin
ODOO_PASSWORD=CHANGE_ME
ODOO_MODE=cloud
ODOO_HITL_THRESHOLD=500
ENVFILE
    chmod 600 "$ENV_TARGET"
    echo "    Written: $ENV_TARGET  (edit ODOO_PASSWORD before starting orchestrator)"
else
    echo "    .env.odoo already exists — skipping"
fi

# ── 9. Security guard hook ───────────────────────────────────────────────────
echo "[9/9] Installing security guard pre-commit hook..."
if [[ -d "$VAULT_DIR/.git" ]]; then
    cd "$VAULT_DIR"
    .venv/bin/python security_guard.py --install-hook
fi

echo ""
echo "=================================================="
echo "Cloud VM setup complete."
echo ""
echo "Next steps:"
echo "  1. Edit /etc/odoo/odoo.conf — change admin_passwd"
echo "  2. Edit $VAULT_DIR/.env.odoo — set ODOO_PASSWORD"
echo "  3. Browse to https://$DOMAIN to complete Odoo setup"
echo "  4. cd $VAULT_DIR && pm2 start ecosystem.config.js && pm2 save"
echo "  5. Run the vault sync: git remote add origin <your-repo> && git push -u origin main"
echo "=================================================="
