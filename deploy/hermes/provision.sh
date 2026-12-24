#!/usr/bin/env bash
# Stage an isolated Hermes profile, prove the tracker connection, and switch the poller.
set -euo pipefail
umask 077

archive=${1:?Bundle path required}
app=/opt/budugu
home=/var/lib/budugu-hermes
hermes_python=/usr/local/lib/hermes-agent/venv/bin/python
work=$(mktemp -d /root/.budugu-hermes-switch.XXXXXX)
canary_pid=
cutover=0
success=0
cleanup() {
    if [[ -n "$canary_pid" ]]; then
        kill "$canary_pid" 2>/dev/null || true
        wait "$canary_pid" 2>/dev/null || true
    fi
    if [[ $cutover == 1 && $success == 0 ]]; then
        echo 'Switch verification failed. Restoring the standalone Telegram service.'
        bash "$work/deploy/hermes/rollback.sh"
    fi
    rm -f -- "$archive"
    rm -rf -- "$work"
}
trap cleanup EXIT

tar -xzf "$archive" -C "$work"
"$hermes_python" -c 'from mcp.server.fastmcp import FastMCP; from hermes_cli.main import main; from telegram.ext import Updater'
if systemctl is-active --quiet budugu-hermes.service; then
    echo 'Hermes already owns this Telegram bot.'
    exit 1
fi
if ! id budugu-hermes >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$home" --shell /usr/sbin/nologin budugu-hermes
fi
install -d -m 0755 "$app/hermes"
install -m 0644 "$work"/deploy/hermes/{ledger_mcp,gateway,telegram_commands,operation_identity}.py "$app/hermes/"
install -d -o budugu-hermes -g budugu-hermes -m 0700 "$home" "$home/workspace" \
    "$home/skills" "$home/skills/budugu-tracker" "$home/skills/today" "$home/skills/source-nutrition" \
    "$home/skills/workbook-design" "$home/skills/proactive-assistant" "$home/skills/notion-tracker" "$home/skills/personal-assistant"
install -o budugu-hermes -g budugu-hermes -m 0600 "$work/deploy/hermes/SOUL.md" "$home/SOUL.md"
for skill in budugu-tracker today source-nutrition workbook-design proactive-assistant notion-tracker personal-assistant; do
    install -o budugu-hermes -g budugu-hermes -m 0600 "$work/deploy/hermes/skills/$skill/SKILL.md" "$home/skills/$skill/SKILL.md"
done
cd "$work"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$work" "$app/.venv/bin/python" "$work/deploy/hermes/stage.py"
chown budugu-hermes:budugu-hermes "$home/config.yaml" "$home/bridge.key" "$home/.env"

# The canary uses a fixture ledger and the existing production spending ledger.
canary_id=$("$app/.venv/bin/python" -c 'import secrets; print("fixture-"+secrets.token_hex(12))')
BUDUGU_CANARY_ID="$canary_id" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$work" \
    "$app/.venv/bin/python" "$work/deploy/hermes/stage.py" canary > "$work/canary.log" 2>&1 &
canary_pid=$!
sleep 1
kill -0 "$canary_pid"
if ! (cd "$home/workspace" && timeout 105 runuser -u budugu-hermes -- env HOME="$home" HERMES_HOME="$home" \
    PYTHONDONTWRITEBYTECODE=1 /usr/local/bin/hermes chat -Q --max-turns 6 \
    -q 'Use the Budugu tracker MCP read_settings tool and give me the workbook URL it returns. Respond with that URL alone.') \
    > "$work/hermes-smoke.log" 2>&1; then
    grep -E '^[A-Z]+|HTTP/[0-9]|Traceback|Error|MCP' "$work/hermes-smoke.log" | tail -18
    exit 6
fi
if ! grep -Fq "/spreadsheets/d/$canary_id/edit" "$work/hermes-smoke.log"; then
    grep -E '^[A-Z]+|HTTP/[0-9]|Traceback|Error|MCP|[Uu]navailable' "$work/hermes-smoke.log" | tail -18
    echo 'Hermes did not return the fixture workbook from MCP.'
    exit 7
fi
kill "$canary_pid"
wait "$canary_pid" || true
canary_pid=
echo 'Hermes used the configured model and independently looked up the fixture workbook through MCP.'

read -r -a protected_services <<< "${BUDUGU_PROTECTED_SERVICES:-}"
sites_before=
if [[ ${#protected_services[@]} -gt 0 ]]; then
    sites_before=$(systemctl show "${protected_services[@]}" -p Id -p ActiveState -p MainPID)
fi
backup=$(mktemp -d /root/.budugu-before-hermes.XXXXXX)
"$app/.venv/bin/python" - "$backup" <<'PY'
from pathlib import Path
import sqlite3
import sys

backup = Path(sys.argv[1])
for name in ('state.sqlite','budget.sqlite'):
    with sqlite3.connect(f'file:/var/lib/budugu/{name}?mode=ro',uri=True) as source:
        with sqlite3.connect(backup/name) as target:
            source.backup(target)
print('Backed up existing tracker, reminders, memory, and spending records.')
PY
cp -p "$app"/budugu/*.py "$backup/"

systemctl stop budugu.service
cutover=1
# Acknowledge updates Budugu committed while leaving later ones for Hermes.
cd "$app"
PYTHONDONTWRITEBYTECODE=1 "$app/.venv/bin/python" - <<'PY'
import json
import sqlite3
from dotenv import dotenv_values
from budugu.clients import Telegram

settings = sqlite3.connect('file:/var/lib/budugu/state.sqlite?mode=ro',uri=True)
row = settings.execute("SELECT value FROM settings WHERE key='offset'").fetchone()
if row:
    token = dotenv_values('/etc/budugu/budugu.env')['TELEGRAM_BOT_TOKEN']
    Telegram(token).api('getUpdates',offset=json.loads(row[0]),timeout=0,limit=1)
PY
install -m 0644 "$work"/budugu/*.py "$app/budugu/"
install -d -m 0755 /etc/systemd/system/budugu.service.d
install -m 0644 "$work/deploy/hermes/worker.conf" /etc/systemd/system/budugu.service.d/50-hermes-worker.conf
if [[ -s /root/.config/hevy/key ]]; then
    install -m 0644 "$work/deploy/hermes/hevy-credential.conf" /etc/systemd/system/budugu.service.d/51-hevy-credential.conf
fi
install -m 0644 "$work/deploy/hermes/budugu-hermes.service" /etc/systemd/system/budugu-hermes.service
install -m 0700 "$work/deploy/hermes/rollback.sh" "$app/hermes/rollback.sh"
systemd-analyze verify /etc/systemd/system/budugu.service /etc/systemd/system/budugu-hermes.service
systemctl daemon-reload
systemctl start budugu.service
# Wait for the live worker and verify that the private tracker bridge sees the real account.
"$app/.venv/bin/python" - <<'PY'
import json
import time
from urllib.request import Request,urlopen
from urllib.error import URLError
from dotenv import dotenv_values

secret = dotenv_values('/etc/budugu/hermes-bridge.env')['BUDUGU_HERMES_SECRET']
workbook = dotenv_values('/etc/budugu/budugu.env')['BUDUGU_SPREADSHEET_ID']
query = Request('http://127.0.0.1:18769/ledger',data=b'{"method":"read_settings"}',headers={
    'Authorization':'Bearer '+secret,'Content-Type':'application/json',
})
for _ in range(15):
    try:
        with urlopen(query,timeout=3) as f:
            settings = json.load(f)['data']
        assert f'/spreadsheets/d/{workbook}/' in settings['sheet_url']
        print('Live Hermes bridge verified against the existing workbook.')
        break
    except URLError:
        time.sleep(1)
else:
    raise SystemExit('Tracker worker did not become ready.')
PY
gateway_log="$home/logs/gateway.log"
previous_log_lines=0
if [[ -f "$gateway_log" ]]; then
    previous_log_lines=$(wc -l < "$gateway_log")
fi
systemctl reset-failed budugu-hermes.service 2>/dev/null || true
systemctl enable --now budugu-hermes.service
invocation=$(systemctl show -p InvocationID --value budugu-hermes.service)
for attempt in $(seq 1 17); do
    sleep 2
    if ! systemctl is-active --quiet budugu-hermes.service ||
       [[ $(systemctl show -p InvocationID --value budugu-hermes.service) != "$invocation" ]]; then
        echo 'Hermes exited during Telegram startup.'
        journalctl -u budugu-hermes.service "_SYSTEMD_INVOCATION_ID=$invocation" --no-pager -o cat | tail -20
        exit 9
    fi
done
logs=$(tail -n "+$((previous_log_lines+1))" "$gateway_log")
if ! grep -Ei 'telegram.*connected|connected.*telegram|telegram.*polling' <<< "$logs" | tail -4; then
    printf '%s\n' "$logs" | tail -25
    echo 'Hermes did not confirm a Telegram connection.'
    exit 10
fi
if grep -Ei 'telegram.*(conflict|unauthorized|failed to connect)|no platforms connected' <<< "$logs"; then
    exit 11
fi
if [[ ${#protected_services[@]} -gt 0 ]]; then
    sites_after=$(systemctl show "${protected_services[@]}" -p Id -p ActiveState -p MainPID)
    test "$sites_before" = "$sites_after"
fi
success=1
echo 'Hermes owns the Telegram connection. Budugu remains the tracker worker.'
