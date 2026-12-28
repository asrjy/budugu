#!/usr/bin/env bash
set -euo pipefail
umask 077

bundle=${1:?Path to Budugu deployment archive required}
app_dir=/opt/budugu
config_dir=/etc/budugu
state_dir=/var/lib/private/budugu
unit=/etc/systemd/system/budugu.service
for target in "$app_dir" "$config_dir" "$state_dir" "$unit"; do
    if [[ -e "$target" ]]; then
        printf 'Budugu installation path already exists: %s\n' "$target" >&2
        exit 1
    fi
done

staging=$(mktemp -d /root/.budugu-stage.XXXXXX)
trap 'rm -rf -- "$staging"; rm -f -- "$bundle"' EXIT
tar -xzf "$bundle" -C "$staging"

install -d -m 0755 "$app_dir" "$app_dir/budugu"
install -m 0644 "$staging"/budugu/*.py "$app_dir/budugu/"
install -d -m 0755 "$app_dir/budugu/mealify_assets"
install -m 0644 "$staging"/budugu/mealify_assets/{Inter.ttf,OFL.txt} "$app_dir/budugu/mealify_assets/"
install -m 0644 "$staging/requirements.txt" "$app_dir/requirements.txt"
python3 -m venv "$app_dir/.venv"
PIP_CONFIG_FILE=/dev/null "$app_dir/.venv/bin/pip" install --quiet --no-cache-dir \
    --index-url https://pypi.org/simple -r "$app_dir/requirements.txt"
chmod -R a+rX "$app_dir/.venv"

install -d -m 0700 "$config_dir" "$state_dir"
install -m 0600 "$staging/runtime.env" "$config_dir/budugu.env"
install -m 0600 "$staging/google-service-account.json" "$config_dir/google-service-account.json"
install -m 0600 "$staging/budget.sqlite" "$state_dir/budget.sqlite"
install -m 0644 "$staging/deploy/budugu.service" "$unit"
systemd-analyze verify "$unit"
systemctl daemon-reload
systemctl enable --now budugu.service
