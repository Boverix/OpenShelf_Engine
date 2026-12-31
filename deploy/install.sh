#!/bin/sh
# Install or update OpenShelf as systemd services. Run as root from a checkout.
set -eu
source_dir=$(cd "$(dirname "$0")/.." && pwd)
app=/opt/openshelf
data=/var/lib/openshelf

apt-get update -qq
apt-get install -y -qq postgresql python3-psycopg openssl >/dev/null

# Sized for a 4 GB machine. These apply to every PostgreSQL cluster here, so the
# server is restarted only when they change.
settings='shared_buffers = 768MB
effective_cache_size = 2GB
work_mem = 16MB
maintenance_work_mem = 256MB
max_wal_size = 4GB'
changed=
for dir in /etc/postgresql/*/main/conf.d; do
  if [ "$(cat "$dir/openshelf.conf" 2>/dev/null)" != "$settings" ]; then
    printf '%s\n' "$settings" > "$dir/openshelf.conf"
    changed=1
  fi
done
if [ -n "$changed" ]; then systemctl restart postgresql; else systemctl start postgresql; fi

id openshelf >/dev/null 2>&1 || useradd --system --home-dir "$data" --shell /usr/sbin/nologin openshelf
install -d -m 755 "$app"
install -d -m 750 -o openshelf -g openshelf "$data"
rm -rf "$app/openshelf"
cp -r "$source_dir/openshelf" "$app/openshelf"
find "$app/openshelf" -name __pycache__ -prune -exec rm -rf {} +
chmod -R a+rX "$app"
# An existing configuration is never overwritten.
[ -f "$data/config.yaml" ] || install -m 640 -o openshelf -g openshelf "$source_dir/config.yaml" "$data/config.yaml"

# The system user "openshelf" reaches its own database through the local socket.
as_postgres() { runuser -u postgres -- "$@"; }
as_postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname = 'openshelf'" | grep -q 1 \
  || as_postgres createuser openshelf
as_postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname = 'openshelf'" | grep -q 1 \
  || as_postgres createdb -O openshelf -E UTF8 -T template0 openshelf

cd "$data"
runuser -u openshelf -- env PYTHONPATH="$app" python3 -m openshelf --config "$data/config.yaml" init

install -m 644 "$source_dir"/deploy/*.service "$source_dir"/deploy/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable openshelf-api.service openshelf-resume.service openshelf-feed.service
systemctl enable --now openshelf-backup.timer openshelf-check.timer openshelf-monitor.timer openshelf-sync.timer
systemctl restart openshelf-api.service openshelf-feed.service
# Optional: enabled by hand once it has a token (TELEGRAM.md).
systemctl try-restart openshelf-telegram.service
echo "Installed. Web interface: http://127.0.0.1:8750"
echo "Access token: sudo cat $data/data/api.token"
