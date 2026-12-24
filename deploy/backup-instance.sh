#!/usr/bin/env bash
# Linux systemd deployment. Keep the decryption key on a separate machine.
set -euo pipefail
umask 077
arguments=(
    create
    --source worker=/var/lib/budugu
    --source hermes=/var/lib/budugu-hermes
    --source config=/etc/budugu
    --source hevy=/root/.config/hevy/key
    --source installation=/opt/budugu
    --source worker-unit=/etc/systemd/system/budugu.service
    --source worker-overrides=/etc/systemd/system/budugu.service.d
    --source gateway-unit=/etc/systemd/system/budugu-hermes.service
    --exclude 'hermes/.cache'
    --exclude 'hermes/cache'
    --exclude 'hermes/audio_cache'
    --exclude 'hermes/image_cache'
    --exclude 'hermes/logs'
    --exclude 'installation/.venv'
    --output-dir /var/backups/budugu
    --gpg-home /var/lib/budugu-backup/gnupg
    --recipient "${BUDUGU_BACKUP_RECIPIENT:?Configure the recovery public key recipient}"
    --status-file /var/backups/budugu/status.json
)
if [[ -n "${BUDUGU_BACKUP_REMOTE:-}" ]]; then
    arguments+=(--remote "$BUDUGU_BACKUP_REMOTE" --rclone-config "${BUDUGU_BACKUP_RCLONE_CONFIG:?Set the private rclone configuration path}")
fi
cd /opt/budugu
exec /opt/budugu/.venv/bin/python -m budugu.backup "${arguments[@]}"
