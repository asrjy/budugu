#!/usr/bin/env bash
set -euo pipefail
if systemctl cat budugu-hermes.service >/dev/null 2>&1; then
    systemctl disable --now budugu-hermes.service
fi
for override in 50-hermes-worker.conf 51-hevy-credential.conf; do
    if [[ -f "/etc/systemd/system/budugu.service.d/$override" ]]; then
        rm -- "/etc/systemd/system/budugu.service.d/$override"
    fi
done
systemctl daemon-reload
systemctl restart budugu.service
systemctl is-active --quiet budugu.service
