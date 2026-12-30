#!/bin/sh
# Install or update OpenShelf as systemd services. Run as root from a checkout.
set -eu
source_dir=$(cd "$(dirname "$0")/.." && pwd)
app=/opt/openshelf
data=/var/lib/openshelf

id openshelf >/dev/null 2>&1 || useradd --system --home-dir "$data" --shell /usr/sbin/nologin openshelf
install -d -m 755 "$app"
install -d -m 750 -o openshelf -g openshelf "$data"
rm -rf "$app/openshelf"
cp -r "$source_dir/openshelf" "$app/openshelf"
find "$app/openshelf" -name __pycache__ -prune -exec rm -rf {} +
chmod -R a+rX "$app"
# An existing configuration is never overwritten.
[ -f "$data/config.yaml" ] || install -m 640 -o openshelf -g openshelf "$source_dir/config.yaml" "$data/config.yaml"

cd "$data"
runuser -u openshelf -- env PYTHONPATH="$app" python3 -m openshelf --config "$data/config.yaml" init

install -m 644 "$source_dir"/deploy/*.service "$source_dir"/deploy/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable openshelf-api.service openshelf-resume.service
systemctl enable --now openshelf-backup.timer openshelf-check.timer openshelf-monitor.timer
systemctl restart openshelf-api.service
echo "Installed. Web interface: http://127.0.0.1:8750"
echo "Access token: sudo cat $data/data/api.token"
