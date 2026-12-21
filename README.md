# Budugu

Your own personal assistant in Telegram. Budugu combines a tool-using [Hermes Agent](https://github.com/NousResearch/hermes-agent) with a persistent personal ledger, a budgeted OpenRouter connection, and optional health and productivity integrations. Talk to it naturally, send a photo or voice note, ask it to remember something, or schedule a reminder.

[**Explore the interactive system blueprint**](docs/index.html) · [Architecture diagram](ARCHITECTURE.md)

## What it does

- Logs meals, calories and macros, habits, workouts, and everyday notes. It can correct, move, delete and restore entries.
- Uses food composition references from USDA and web search when helpful, alongside portion estimates. Estimates depend on the information available.
- Remembers explicit facts and preferences, delivers reminders and check-ins, and supports agent-driven research and scheduled follow-ups.
- Builds a daily tracker in Notion, a tab per month in Google Sheets, or keeps everything in its local SQLite ledger.
- Optionally imports Garmin steps, total calorie burn, active calories, average stress and resting heart rate, and reads workout history from Hevy.
- Rolls up completed Sunday–Saturday weeks in Notion page mode and highlights recorded goals with subtle cell text backgrounds.

## Quick start

Each Budugu instance has one Telegram owner. A fresh instance needs a Telegram bot token, an OpenRouter API key with credits, and a computer that can stay online. Notion, Sheets, Garmin and Hevy are optional.

### 1. Install prerequisites

Use Linux, macOS, or WSL2 with Git and Python 3.11 or later. Install Hermes Agent using its [official setup guide](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart).

```sh
curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash
```

Budugu uses its own Hermes profile and configures inference through the local Budugu relay. If the launcher cannot find the Hermes virtual environment automatically, set `BUDUGU_HERMES_PYTHON` to its Python executable. For Telegram voice notes, install FFmpeg (including `ffprobe`), for example `sudo apt install ffmpeg` on Ubuntu or `brew install ffmpeg` on macOS.

For a lightweight bot without Hermes, use the standalone option in step 4 and skip the Hermes installation. The full personal agent experience uses Hermes.

### 2. Clone and install Budugu

```sh
git clone https://github.com/asrjy/budugu.git
cd budugu
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp .env.example .env
chmod 600 .env
```

You need repository access if the repository is private. The Python package also builds into a wheel with the bundled Hermes adapter and skills.

### 3. Get your keys

Create a new bot by messaging [@BotFather](https://t.me/BotFather) with `/newbot`. Create an [OpenRouter API key](https://openrouter.ai/keys) and add credits on your account. Open the local `.env` in your editor and fill in the following fields.

```dotenv
TELEGRAM_BOT_TOKEN=
OPENROUTER_API_KEY=
BUDUGU_TIMEZONE=Europe/London
BUDUGU_MONTHLY_BUDGET_USD=8
```

Choose your IANA time zone, such as `Asia/Kolkata` or `America/New_York`. The supplied template uses UTC. Keep the environment file private. Leave the optional fields empty for a local-only tracker.

### 4. Pair your account and start

```sh
budugu setup
budugu start
```

Open your bot's private Telegram chat and send the one-time `/start …` message printed by setup within five minutes. The pairing stores your Telegram user ID. If you already know your ID, set `BUDUGU_OWNER_ID` before setup. A token with an existing Telegram webhook or another running poller must be freed first.

`budugu start` supervises the worker and Hermes gateway. Keep the terminal running or configure an always-on service below. Press Ctrl+C to stop both. To validate credentials while the instance is stopped, run `budugu check`. The check avoids paid inference and verifies the Telegram bot, configured primary tracker and OpenRouter key. Fitness credentials are validated when used.

Standalone is available with `budugu setup --standalone` and `budugu start --standalone`. It provides the lightweight conversation and tracker workflow, with its built-in commands and scheduled reminders. Hermes mode adds the general tool-using agent, skills, voice transcription, and agent-scheduled work.

### 5. Start talking

Try these messages in a private chat with your bot.

| Message | Result |
| --- | --- |
| Had two eggs and toast for breakfast | Estimate and log the meal, with a brief acknowledgement |
| A photo of dinner, with the portion if known | Identify the food and estimate macros |
| I worked out today | Record a workout |
| I woke up at 8:15 | Add a daily note |
| Remind me tomorrow at 7 to take my vitamins | Persist a reminder |
| Remember my usual shake contains one scoop of whey | Save a reusable fact |
| What did I eat yesterday? | Retrieve the ledger |
| Move yesterday's lunch to Monday | Read and correct the identified entry |
| Find nutrition references for this recipe | Search and calculate using sources |
| Every weekday, send me a short tech news briefing | Ask Hermes to create a scheduled agent job |

The agent's behavior is described by its profile, saved memory and skills. You can ask it to remember a preference, adjust the level of proactive questions, or refine a recurring job through chat.

## Connect your tracker and fitness accounts

Stop Budugu before updating its environment. Restart it after changing credentials. Keep one instance per Telegram bot token.

### Notion (recommended for the daily page)

1. Create a private, empty Notion page.
2. Create an [internal integration](https://www.notion.so/profile/integrations) in the workspace, with read, insert and update content capabilities.
3. On the page, open its connections menu and connect the integration. Page access is also required for the page's descendants.
4. Copy the integration secret and the page URL into `.env`.

```dotenv
NOTION_API_KEY=
NOTION_PARENT_PAGE=
BUDUGU_NOTION_LAYOUT=page
```

Use the [Notion authorization guide](https://developers.notion.com/docs/authorization) for the workspace-specific steps. A fresh managed page creates date headings in newest-first order, one daily summary table, and a Notes toggle with meal-level details and activity. With Garmin, the daily table adds total burn, offset, steps, active calories, stress and resting heart rate. Protein and available step-goal highlights use the recorded targets. Without Garmin, meal calories and the three macros are shown.

Completed weeks have a target/value table between the following Sunday and the preceding Saturday, with workouts and nutrition-goal counts. Garmin contributes energy-balance and health-goal metrics when available. Active rest shows a placeholder until you provide a rule. Customize targets through chat.

Set `BUDUGU_NOTION_LAYOUT=database` before first start if you prefer daily and entry databases with monthly views. This setting selects the layout of a fresh tracker. An existing tracker retains its stored schema. The ledger remains the source of its tracked entries and managed totals; use chat to correct those values. Hermes has Notion block and view tools for additional layout changes within the integration's permissions.

### Google Sheets

Create a spreadsheet, enable Google Sheets API in a Google Cloud project, create a service account and save its JSON credential file privately. Share the spreadsheet with that service account as an editor. See [Google's service-account guide](https://developers.google.com/workspace/guides/create-credentials#service-account).

```dotenv
BUDUGU_SPREADSHEET_ID=
GOOGLE_APPLICATION_CREDENTIALS=/absolute/private/path/service-account.json
```

If Notion and Sheets are both configured, Notion is the primary tracker; Sheets remains available to the workbook tools. Sheets generates month tabs from the ledger and supports workbook inspection and shared layout changes.

### Garmin and Hevy (optional)

For Garmin, generate a Personal API key in your Garmin Connect account if your account supports it. For Hevy, create an API key through your Hevy account. Add either or both.

```dotenv
GARMIN_API_KEY=
HEVY_API_KEY=
```

Garmin refreshes today's readings when relevant entries are logged, and checks completed days at 00:15 and 08:00 local time. Hevy supplies workout history for agent queries and weekly summaries. Fitness API access uses read-only requests. A person without a watch or Hevy account can leave these fields empty.

## Cost and models

Budugu's default model is `deepseek/deepseek-v4.1-flash-1214` via OpenRouter. Voice transcription uses `openai/whisper-large-v3-turbo`. The relay supplies the live local clock, handles chat/vision/web-search calls, and meters model charges. Set `BUDUGU_MONTHLY_BUDGET_USD` to the amount you want the instance to allow each calendar month. The default is $8, leaving some headroom on a $10 credit balance.

The relay records reservations and reported upstream costs in `budget.sqlite`, blocking additional paid requests when the configured allowance is exhausted. Actual provider charges, model availability and external hosting costs depend on your accounts. See [OpenRouter pricing](https://openrouter.ai/models). Deterministic ledger operations and worker reminders continue without paid inference. Use `/spend` in the standalone bot. The provider dashboard also shows actual account usage. The cap governs calls through the Budugu relay.

## Run continuously

A local machine works while it stays awake. For continuous operation, run Budugu on a small Linux server with outbound internet access. The Hermes bridge listens only on loopback by default. No public web server, reverse proxy or change to existing websites is required for the native setup.

Example user-level systemd service for Linux. Save as `~/.config/systemd/user/budugu.service`, replacing the absolute paths with your clone's location.

```ini
[Unit]
Description=Budugu personal assistant
After=network-online.target

[Service]
WorkingDirectory=/absolute/path/budugu
ExecStart=/absolute/path/budugu/.venv/bin/budugu --env-file /absolute/path/budugu/.env start
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```sh
mkdir -p ~/.config/systemd/user
systemctl --user daemon-reload
systemctl --user enable --now budugu.service
journalctl --user -u budugu.service -f
```

For execution after logout, enable lingering for that Linux account if the host administrator allows it. A macOS user can run the launcher in a long-lived terminal session. Stop the service before running setup or check.

## Host another Budugu

Create a new bot token, private Notion page and integration, and an independent service for each owner. The same product code can be reused. Use a separate operating-system account or container for independently trusted owners. The agent has local terminal tools, and a native instance is designed for its own trusted owner.

| Configuration | Per instance |
| --- | --- |
| `TELEGRAM_BOT_TOKEN`, owner pairing | Unique |
| `BUDUGU_STATE_DIR` | Unique directory |
| `BUDUGU_HERMES_HOME` | Unique profile (defaults to state directory's `hermes`) |
| `BUDUGU_BRIDGE_PORT` | Unique port on a shared host (default 18769) |
| Notion page/integration, Sheets credentials | Own private tracker |
| Garmin / Hevy | Optional owner-specific credentials |
| OpenRouter key | Owner-specific or shared by the host |

When instances share the same OpenRouter key, the host can set `BUDUGU_BUDGET_DB` to a shared SQLite budget file and the same monthly cap, with appropriate filesystem permissions. SQLite needs a local filesystem supporting file locks. A shared budget file deliberately shares spending accounting across those instances. For separately administered hosts, prefer distinct capped provider keys. Keep each owner's state, credentials and profile private.

Run a separately configured instance by specifying its environment file, for example `budugu --env-file /private/alex/.env start`. Use absolute paths for instance state and credentials in a service configuration.

## Data and maintenance

By default, `.budugu-state/` contains `state.sqlite` (entries, settings, reminders, memory, sync work and outbox), `budget.sqlite`, and `hermes/` (agent sessions, skills, schedules, workspace and private relay key). The two processes share local state through the authenticated bridge. An agent terminal can access files available to its OS account, so filesystem permissions matter.

- **Backups** — stop the service and back up the entire private state directory, environment configuration and external credential files. Use SQLite's online backup API if the database must stay active.
- **Updates** — stop the service, run `git pull`, activate the virtual environment, run `python -m pip install -e .`, and start the service. Existing profile skills and SOUL are preserved by the portable setup.
- **Troubleshooting** — use `budugu check` while stopped. For a 409 Telegram error, stop the other poller. For missing tracker data, check that the integration is connected to the page or spreadsheet, then review the worker output. Failed sync work is retained for retries.
- **Reconfiguration** — keep the same state directory when restarting your own bot. Use a new directory for a different owner. Protect your `.env`, service-account JSON, database and Hermes profile.

## Development and architecture

```sh
python -m unittest discover -s tests
python scripts/update_architecture.py
python scripts/update_architecture.py --check
```

The [interactive blueprint](docs/index.html) runs entirely in a browser from the local file. Explore the component map, end-to-end flows, instance configuration, tracker data model, costs and extension points. The [generated architecture diagram](ARCHITECTURE.md) links the current model and tool definitions to source files. On macOS, `python scripts/update_architecture.py --install-refresh` enables the existing automatic diagram refresh.

| Path | Purpose |
| --- | --- |
| `budugu/cli.py` | Portable setup, pairing and launcher |
| `budugu/__main__.py` | Worker, scheduler, synchronization and standalone Telegram loop |
| `budugu/bridge.py`, `budugu/clients.py` | Private HTTP bridge and budgeted model relay |
| `budugu/store.py`, `budugu/ledger.py` | SQLite data model and canonical tracker actions |
| `budugu/managed_page.py`, `budugu/notion.py`, `budugu/notion_blocks.py` | Notion page, database and block operations |
| `budugu/sheets.py`, `budugu/workbook_layout.py` | Sheets renderer and layout tools |
| `budugu/garmin.py`, `budugu/weekly.py`, `budugu/integrations.py` | Fitness imports and weekly rollups |
| `deploy/hermes/` | Hermes runtime adapter, tool server and bundled skills |
| `deploy/install.sh`, `deploy/hermes/provision.sh` | Legacy VPS migration and service helpers |
| `docs/index.html` | Interactive ecosystem blueprint |

Use the portable CLI for a fresh instance. The legacy deployment scripts are retained for deployments already using the earlier systemd arrangement.
