# Budugu

Your own personal assistant in Telegram. Budugu combines a tool-using [Hermes Agent](https://github.com/NousResearch/hermes-agent) with a persistent personal ledger, a budgeted OpenRouter connection, and optional health and productivity integrations. Talk to it naturally, send a photo or voice note, ask it to remember something, or schedule a reminder.

[**Explore the interactive system blueprint**](docs/index.html) · [Architecture diagram](ARCHITECTURE.md)

Choose where to run Budugu.

- [On your laptop](#run-on-your-laptop) — keep a terminal open while your computer is awake.
- [On your own VPS](#run-continuously) — run continuously using systemd.
- [Alongside an existing Budugu on a shared VPS](#host-another-budugu) — give each owner their own bot, state and service.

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

Use the [Notion authorization guide](https://developers.notion.com/docs/authorization) for the workspace-specific steps. A fresh managed page creates date headings in newest-first order, one daily summary table, and a Notes toggle with meal-level details and activity. With Garmin, the daily table adds total burn, offset, steps, active calories, stress and resting heart rate. Protein and available step-goal highlights use the recorded targets. Every daily page also includes dietary fiber in grams and Mobility (Y/N when recorded). Fiber totals use the meal fiber amounts; a day with missing meal fiber data has a blank total. Without Garmin, the summary shows calories, the three macros, fiber and mobility.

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

Choose `/garmin` from the Telegram command menu to pull today's latest Garmin readings immediately. Budugu saves the available measurements and updates the daily Notion page when configured. It reports whether the page was updated or synchronization is still queued. The command calls the worker directly and consumes zero AI tokens.

## Everyday commands and personal records

In Hermes mode the Telegram menu routes `/garmin`, `/today`, `/week`, `/spend`, `/status`, `/undo`, `/reminders`, `/sync`, `/goals` and `/commitments` directly to the worker. These commands need zero model inference. The standalone worker supports the corresponding commands.

### Mealify a logged meal

Send a Telegram photo with `/mealify` in its caption, select `/mealify` before sending a photo, or reply to an existing photo with `/mealify`. Tap a number or reply with it to pick a logged meal. Add a name or slot to narrow the list, such as `/mealify curry and roti` or `/mealify lunch`. Use `/mealify YYYY-MM-DD` for a specific date.

Budugu replies with a square, 1080 × 1080 photo with the saved calories, protein, carbs, fat, and fiber when available. Forward it or save it from Telegram to share elsewhere. The command uses the existing tracker entry and runs locally without model inference. Use `/mealify cancel` to discard a pending selection.

Meals can identify breakfast, lunch, dinner or snack; an explicit skipped meal resolves its slot. All three main slots must be logged or explicitly skipped for a day to count as complete. Weekly calorie deficit/surplus counts use completed nutrition days with available burn data. Partial intake remains visible. Managed projection sync preserves detected manual edits for review instead of silently replacing them. Use a typed ledger correction to import a verified manual change, or authorize restoring the ledger projection. History records retain exact previous and current values, and technical retries with the same operation identity return the original receipt.

The personal-assistant skill adds persistent commitments, searchable knowledge, measurable and qualitative goals, and conditional automation drafts. A new scheduled rule is reviewed and approved before activation. Routine conditions and meal prompts run deterministically. Ask Budugu to change or pause a rule, review progress, or retrieve a saved reference.

Verified food and recipe versions can be scaled without new paid research. USDA lookups have a persistent reference cache. Garmin's authorized sleep summaries, HRV and Body Battery readings are imported separately from the daily tracker layout. Trend comparisons require substantial data coverage and meaningful magnitude; missing days do not count as zero. Learned preferences retain evidence. Reusable typed workflows are tested using isolated fixtures before activation; previous versions and failures can be inspected through chat.

### Telegram dashboard

The optional Mini App opens from the **Dashboard** button in the owner's Budugu chat. Use it to browse meal history, edit a meal's name, summary, note, portion or date, delete a logged meal, discard a draft, and mark meal slots as skipped. Meal rows show a short name and summary, with notes and longer original names under **Details**. Log meals and confirm drafts in chat. The dashboard also shows 7- and 30-day trends, upcoming reminders, commitments, goals, and meal check-in times. Dashboard actions use the same ledger and sync queue as chat and run without model calls.

The top of Today shows logged intake and macros alongside Garmin total burn, energy balance, and progress toward the step goal when Garmin provides one. Trends shows intake minus burn on days with meal and burn readings. It labels partial meal logs and today’s balance and uses finalized days for the average and net total. Today shows the latest Body Battery score Garmin has synchronized. Recovery details shows the wake-up score when a sample exists within 30 minutes of sleep end, including how many minutes before or after waking Garmin recorded it. Trends includes the wake-up score and the daily high. Dates without a reading appear as gaps.

Opening the dashboard shows the saved readings, then checks Garmin Connect for today’s activity, sleep, overnight HRV, and Body Battery in the background. **Refresh** checks again and shows a confirmation when the readings change. Starting at 05:00 local time, Budugu retries missing overnight readings every 30 minutes. It also imports recent history from 08:00.

**History** opens on yesterday, using the instance’s time zone. Choose **Weekly** to see the most recent completed Sunday–Saturday summary or select a date in an earlier week. If the published summary is unavailable, the dashboard calculates a labeled summary from local tracker entries. **Agenda** shows pending cards from today’s Spaced Sets plan, review and unseen counts, and links to the plan and full due queue.

**Foods** shows the current saved food references with serving sizes and nutrition, plus nutrition-label sources from past meal logs. Save a food reference from chat to make its label values reusable.

Open **Trends → Insights** or use `/insights` to see repeatable patterns across the last 90 completed dates. Comparisons use Garmin sleep and recovery readings alongside complete meal logs and explicitly recorded workouts and habits. A pattern must have at least 24 matched dates and hold in both halves of the period. Budugu sends at most one new insight per week without model calls. Pause these alerts from Insights or with `/insights pause`.

Open **Memory** to search, inspect, correct or forget Budugu's saved facts and learned preferences. The view shows recorded sources and evidence where available. Forgetting removes the item from active memory. Audit history, old chats and Hermes's separate profile memory stay outside this view.

The dashboard uses the Spaced Sets theme and follows Telegram’s color scheme by default. Use **◐** to choose a light or dark theme on this device. Timestamped note entries start on separate lines in the dashboard, tracker views, and chat reports.

To preview the screens, run `python scripts/preview_miniapp.py` and open the printed URL. The preview uses an in-memory sample ledger. Add `--port 18775` if the default port is in use.

To enable the Mini App on an existing Hermes worker:

1. Add `BUDUGU_MINIAPP_URL=https://your-host.example/budugu/` to the worker's environment file. The optional `BUDUGU_MINIAPP_PORT` defaults to `18772`.
2. In the HTTPS server for that hostname, proxy only the dashboard path to its dedicated localhost listener. For Caddy, add this inside your site's block:

   ```caddy
   @buduguDashboard path /budugu /budugu/*
   handle @buduguDashboard {
       reverse_proxy 127.0.0.1:18772 {
           header_up -Cookie
       }
   }
   ```

   For Nginx, add this inside the HTTPS server block:

   ```nginx
   location /budugu/ {
       proxy_pass http://127.0.0.1:18772;
       proxy_read_timeout 55s;
       client_max_body_size 8k;
   }
   ```

3. Restart the worker. It registers the **Dashboard** chat menu button for the paired owner. Existing slash commands can still be typed in chat. Open the dashboard from Telegram to establish a session. Reopen it if the session expires.

Telegram serves the launch button, and your HTTPS server serves the app. The dashboard verifies Telegram's signed launch data and checks the paired Telegram owner before reading or writing records. Keep the Hermes relay on its private port. To disable the dashboard, remove its URL setting and proxy route, then reset the owner's bot menu with Telegram's `setChatMenuButton` using `menu_button.type=default`.

## Cost and models

Budugu's default model is `deepseek/deepseek-v4.1-flash-1214` via OpenRouter. Voice transcription uses `openai/whisper-large-v3-turbo`. The relay supplies the live local clock, handles chat/vision/web-search calls, and meters model charges. Set `BUDUGU_MONTHLY_BUDGET_USD` to the amount you want the instance to allow each calendar month. The default is $8, leaving some headroom on a $10 credit balance.

The relay records reservations and reported upstream costs in `budget.sqlite`, blocking additional paid requests when the configured allowance is exhausted. Actual provider charges, model availability and external hosting costs depend on your accounts. See [OpenRouter pricing](https://openrouter.ai/models). Deterministic ledger operations and worker reminders continue without paid inference. Use `/spend` in either Telegram mode. The provider dashboard also shows actual account usage. The cap governs calls through the Budugu relay. Local forecasts and 75%/90% allowance alerts need no paid inference. The configured primary model remains responsible for substantive reasoning. The optional catalog check in `scripts/check_model_routing.py` screens cheaper structured-output models by actual pricing before any quality evaluation. An alternate route remains disabled without a demonstrated correctness and cost benefit.

In Hermes mode, ask Budugu how much the OpenRouter key has spent. The `get_openrouter_usage` tool retrieves provider-reported dollar totals for the current UTC day, week and month without using inference to perform the lookup. Daily and monthly periods differ from the tracker time zone when it is outside UTC. The bundled `daily_token_report.py` script can also be scheduled as a Hermes no-agent job to report token statistics, billed spend and the key's remaining allowance. It uses the private relay and does not need the upstream key in the agent profile. [OpenRouter usage and limits](https://openrouter.ai/docs/api_reference/limits).

## Run on your laptop

Budugu works on macOS, Linux, and Windows through WSL2. You can talk to the Telegram bot from your phone while the assistant runs on your laptop. All network connections are outbound, and the private relay listens on your own computer.

1. Install Python 3.11+, Git and Hermes using [step 1 of the quick start](#1-install-prerequisites). Install FFmpeg if you want voice notes.
2. Clone the repository, install the Python package and create your own `.env` using [steps 2–3](#2-clone-and-install-budugu).
3. Pair the bot and leave it running in a terminal.

```sh
cd ~/budugu       # or the directory where you cloned the repository
source .venv/bin/activate
budugu setup     # first time only; send the pairing message in Telegram
budugu start
```

If you closed the terminal or restarted your laptop, reopen the checkout, activate the virtual environment and run `budugu start` again. Keep the same `.env` and state directory to retain your history and settings. Press Ctrl+C to stop the launcher.

Your computer needs internet access and must stay awake to receive messages and run reminders or scheduled jobs on time. A terminal multiplexer can keep the process alive when you detach from the terminal. It cannot keep the laptop awake during sleep. With the optional tracker credentials blank, the personal ledger is stored entirely in local SQLite. Model requests still go to OpenRouter, and Telegram provides the chat interface.

You can later move to a VPS by stopping the laptop instance, copying its private state, configuration and integration credentials to the server, adjusting the paths, and starting the same bot there. Use a single running instance for each Telegram token.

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

For execution after logout, enable lingering for that Linux account if the host administrator allows it. Stop the service before running setup or check. If your server already runs Budugu, use the separate-instance procedure below.

## Host another Budugu

You can run multiple Budugus on one VPS. Each has its own Telegram bot and owner pairing, worker, Hermes profile, and ledger. The Hermes runtime can be shared as a read-only dependency. For a friend, use a separate unprivileged Linux account or container so the agent's terminal has the file permissions of that account. You can operate the service for them while they interact with it entirely through Telegram.

| Configuration | Per instance |
| --- | --- |
| OS account and service name | Unique for separate owners |
| `TELEGRAM_BOT_TOKEN`, owner pairing | Unique bot token; paired to the intended owner |
| `BUDUGU_STATE_DIR` | Unique directory |
| `BUDUGU_HERMES_HOME` | Unique profile (defaults to state directory's `hermes`) |
| `BUDUGU_BRIDGE_PORT` | Unique port on a shared host (default 18769) |
| Notion page/integration, Sheets credentials | Own private tracker |
| Garmin / Hevy | Optional owner-specific credentials |
| OpenRouter key | Own key, or a separate key funded by the host's account |

### Shared VPS example (Ubuntu/Debian with systemd)

This example provisions a second instance for Alex under `/home/budugu-alex`, with its own service and bridge at port 18770. Use a different name and an available port for each additional instance. The original deployment uses port 18769 and the legacy `budugu.service` and `budugu-hermes.service` units. Leave those units and their installation paths in place.

**1. Prepare the new account and its source code.** On the VPS, as the host administrator, check disk space, memory and existing listening ports. Create a Linux account without administrator privileges.

```sh
df -h /
free -h
sudo ss -ltnp

sudo adduser --disabled-password --gecos "" budugu-alex
sudo chmod 700 /home/budugu-alex
sudo install -d -m 700 -o budugu-alex -g budugu-alex /home/budugu-alex/budugu
```

If the VPS already has Python 3.11+, its venv module and Git, reuse them. Install any missing prerequisites from the [quick start](#1-install-prerequisites). Keep your existing services running.

For a private repository, you can transfer a source archive from your laptop. This also lets you provision an instance without giving the new owner a GitHub credential. Run these commands inside your existing Budugu clone on your laptop, replacing the example SSH destination with your server login.

```sh
git archive --format=tar.gz -o /tmp/budugu-source.tar.gz HEAD
scp /tmp/budugu-source.tar.gz admin@your-vps:~/budugu-source.tar.gz
```

Back on the VPS, hand the archive to the new account and install the package as that account.

```sh
sudo install -m 600 -o budugu-alex -g budugu-alex ~/budugu-source.tar.gz /home/budugu-alex/budugu-source.tar.gz
sudo -iu budugu-alex
tar -xzf ~/budugu-source.tar.gz -C ~/budugu
cd ~/budugu
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp .env.example .env
chmod 600 .env
```

Alternatively, if Alex has repository access, clone it into the new account's home and install from the clone. The source archive contains tracked project files, and each instance supplies its own private configuration.

**2. Configure the instance.** The existing legacy deployment places Hermes at `/usr/local/lib/hermes-agent/venv/bin/python`. If that runtime is executable and its libraries are readable by the new account, reuse it; its installation should be maintained by the host administrator. You can test it while logged into the new account.

```sh
/usr/local/lib/hermes-agent/venv/bin/python -c 'from hermes_cli.main import main; from mcp.server.fastmcp import FastMCP; from telegram.ext import Updater'
```

If the shared runtime is unavailable, install Hermes under the new account using the official guide, and leave `BUDUGU_HERMES_PYTHON` empty for automatic detection or specify that account's Hermes Python path.

Edit `/home/budugu-alex/budugu/.env` as the new account. Ask Alex to create a fresh Telegram bot with BotFather and a private Notion page and integration if they want the tracker. They can leave fitness credentials blank.

```sh
nano .env
```

```dotenv
TELEGRAM_BOT_TOKEN=
OPENROUTER_API_KEY=
BUDUGU_TIMEZONE=Asia/Kolkata
BUDUGU_MONTHLY_BUDGET_USD=2
BUDUGU_STATE_DIR=/home/budugu-alex/.budugu-state
BUDUGU_HERMES_HOME=/home/budugu-alex/.budugu-state/hermes
BUDUGU_BRIDGE_PORT=18770
BUDUGU_HERMES_PYTHON=/usr/local/lib/hermes-agent/venv/bin/python
NOTION_API_KEY=
NOTION_PARENT_PAGE=
BUDUGU_NOTION_LAYOUT=page
```

Set the budget to the amount you actually want Alex to use. If you are paying for their requests, make a separate OpenRouter key in your funded account and set a key-level [credit limit and reset interval](https://learn.openrouter.ai/courses/first-request/create-an-api-key). Each key draws from your account balance. A provider limit blocks additional requests once it is reached, and already in-flight requests can finish. Leave headroom accordingly.

**3. Pair Alex and verify the new bot.** While still logged into the new account, run the setup and launch commands.

```sh
budugu --env-file "$HOME/budugu/.env" setup
budugu --env-file "$HOME/budugu/.env" start
```

Give the one-time pairing message to Alex privately and have them send it in their own bot's Telegram conversation. Ask them to send a test message and a tracker entry. Once the test passes, press Ctrl+C and return to your administrator shell with `exit`.

**4. Install a dedicated systemd service.** As administrator, run `sudoedit /etc/systemd/system/budugu-alex.service` and save the following contents. The service runs under the new account and has its own restart behavior.

```ini
[Unit]
Description=Budugu personal assistant for Alex
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=budugu-alex
Group=budugu-alex
WorkingDirectory=/home/budugu-alex/budugu
Environment=HOME=/home/budugu-alex
ExecStart=/home/budugu-alex/budugu/.venv/bin/budugu --env-file /home/budugu-alex/budugu/.env start
Restart=on-failure
RestartSec=5
TimeoutStopSec=75
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemd-analyze verify /etc/systemd/system/budugu-alex.service
sudo systemctl daemon-reload
sudo systemctl enable --now budugu-alex.service
sudo systemctl status budugu-alex.service
sudo journalctl -u budugu-alex.service -f
```

The new bot uses outbound connections to Telegram and its integrations, so you need no public port or reverse proxy. Check its Telegram replies and the journal after startup. To stop or restart the new bot, target its own service.

```sh
sudo systemctl stop budugu-alex.service
sudo systemctl start budugu-alex.service
sudo systemctl restart budugu-alex.service
```

### Who manages the new instance?

- **Host-managed** — you keep the new Linux account without SSH login, manage its service and place its credentials in its private directory. The owner uses Telegram, including Hermes' terminal and skill tools within that account.
- **Owner-managed** — give the owner their own unprivileged account and SSH public-key access if they need to administer the checkout themselves. They can install and run Budugu and may use a user-level service as shown above. Keep credentials and personal data in private directories, limit the account's permissions, and review the host's resource allocation. A dedicated container or VPS provides a stronger boundary when hosting people you do not trust with access to your server.

For the owner-managed option, ask Alex for their SSH **public** key. On a fresh account, install that public key from your administrator shell. Replace the example file path with the public key file you received.

```sh
sudo install -d -m 700 -o budugu-alex -g budugu-alex /home/budugu-alex/.ssh
sudo install -m 600 -o budugu-alex -g budugu-alex /path/to/alex.pub /home/budugu-alex/.ssh/authorized_keys
```

They can then use `ssh budugu-alex@your-vps` if the existing SSH server permits public-key login for that account. If they run a user-level service, keep the administrator-managed service for the new token stopped to avoid two pollers.

### Additional instances for the same owner

Within your own trusted OS account you can use the same checkout and Python virtual environment. Create a separate environment file such as `.env.second` with another Telegram bot token, a unique bridge port, and a separate state directory. Use a different tracker page or spreadsheet and an empty owner ID for pairing. The Hermes home defaults to the instance state directory.

```sh
cp .env.example .env.second
chmod 600 .env.second
# Edit .env.second with its own token, keys and paths:
# BUDUGU_STATE_DIR=.budugu-second
# BUDUGU_BRIDGE_PORT=18771
budugu --env-file .env.second setup
budugu --env-file .env.second start
```

Keep the two launchers in separate terminal sessions or uniquely named services. Run them from the checkout directory for relative paths, or use absolute state and credential paths. The launcher honors already-exported environment variables ahead of the selected file, so use clean terminal sessions without conflicting instance variables.

### Sharing one OpenRouter account

Separate API keys with their own limits let you share the same funded account without distributing your existing key. Budugu also supports a literal shared key and common budget ledger, via `BUDUGU_BUDGET_DB=/absolute/path/budget.sqlite`. All instances participating in that ledger should use the same cap and time zone, and need permission to update the file and SQLite's sidecar files. Reserve this shared filesystem arrangement for instances under the same trusted administration, since each participating account can modify the budget database. Independent budget files have independent caps, even when they use a common upstream key.

### Update or remove a second instance

Stop only its service before updating or checking its configuration. For a Git checkout, update the source and reinstall the package in that account's virtual environment. For a source archive, transfer a new archive and extract it into a fresh release directory, install it, then update the service's working directory and executable path. Keep the absolute state directory, environment file and integration credentials outside any replaced files. Restart the dedicated service after the update.

To take the instance offline, run `sudo systemctl disable --now budugu-alex.service`. Keep its private data directory for backup or migration.

## Data and maintenance

By default, `.budugu-state/` contains `state.sqlite` (entries, settings, reminders, memory, sync work and outbox), `budget.sqlite`, and `hermes/` (agent sessions, skills, schedules, workspace and private relay key). The two processes share local state through the authenticated bridge. An agent terminal can access files available to its OS account, so filesystem permissions matter.

- **Backups** — `python -m budugu.backup create` snapshots explicitly selected state, profile, configuration and credential files, uses SQLite's online backup API for live databases, verifies a manifest, and encrypts with a GPG public key before publication. Keep the decryption key on a separate recovery machine. Use a dedicated backup directory and, optionally, a configured rclone Drive subfolder. The archive retention policy keeps seven daily, four weekly and three monthly recovery points. Use an external scheduler for daily capture and a separate machine for monthly isolated restoration. Linux service examples are in `deploy/budugu-backup.service` and `deploy/budugu-backup.timer`; adjust the paths in `deploy/backup-instance.sh` to your own instance.
- **Updates** — stop the service, run `git pull`, activate the virtual environment, run `python -m pip install -e .`, and start the service. Existing profile skills and SOUL are preserved by the portable setup.
- **Troubleshooting** — use `budugu check` while stopped. For a 409 Telegram error, stop the other poller. For missing tracker data, check that the integration is connected to the page or spreadsheet, then review the worker output. Failed sync work is retained for retries.
- **Reconfiguration** — keep the same state directory when restarting your own bot. Use a new directory for a different owner. Protect your `.env`, service-account JSON, database and Hermes profile.

### Encrypted backup example

Import your recovery machine's public key into a dedicated GPG keyring on the host. Supply all external configuration or credential files and any separately configured profile or budget database as additional source paths. Keep the output directory outside the selected sources.

```sh
python -m budugu.backup create \
  --source state=/absolute/path/to/.budugu-state \
  --source config=/absolute/path/to/.env \
  --output-dir /absolute/path/to/encrypted-backups \
  --gpg-home /absolute/path/to/public-keyring \
  --recipient RECOVERY_PUBLIC_KEY_FINGERPRINT
```

An optional `--remote drive:Budugu-backups --rclone-config /private/rclone.conf` uploads and verifies the encrypted archive. When a direct Drive connection is unavailable, the restricted backup-export example and `scripts/drive_backup_sync.py` support transfer through a machine running Google Drive desktop. This arrangement transfers when that machine is online. The SSH exporter can list and fetch encrypted archives only.

On the independent recovery machine, restore to a **new, isolated** directory and verify the resulting SQLite databases and file manifests. Do not start a second poller or execute restored schedules against live integrations.

```sh
python -m budugu.backup restore /path/to/encrypted-backup.tar.gz.gpg \
  /path/to/new-isolated-restore --gpg-home /path/to/private-recovery-keyring
```

The legacy Linux `budugu-health` timer can monitor service state, backup status and enabled Hermes jobs. Portable instances report tracker queues and recovery integration failures through the worker.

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

### Fold spending

With `BUDUGU_FOLD_SNAPSHOT` set to a readable spending snapshot, `/money` reports today's Fold-linked bank and credit-card spending. At midnight local time, the worker waits for the next Fold refresh and queues the completed day's report. It reports unavailable data if the refresh has not arrived by 00:05. Use `/money yesterday`, `/money week` (Monday to today), `/money month`, `/money YYYY-MM-DD`, or `/money YYYY-MM-DD to YYYY-MM-DD` for other periods. The snapshot initially covers 90 days, retains up to 366 days as it grows, and rechecks the latest seven days for late imports. Missing or stale snapshots are reported as unavailable.

On the Mac, `uv run scripts/fold_snapshot.py` uses the existing Fold scripts and Keychain login. Set `BUDUGU_FOLD_SCRIPTS` to their parent directory if needed. Keep snapshots private. They include account labels, sync status, times, merchant names, categories and amounts. Raw narrations, OAuth credentials and full account numbers are not required in the snapshot. The exporter skips cash-flow exclusions, split children, identified investments, internal transfers and credit card repayments. Refunds are recognised by refund group or Refund/Return category on credits and reduce spending on the credit date. Untagged transactions can still be misclassified.

Use `/money help` for syntax. Add a period after `transactions`, `categories`, `merchants`, `compare`, `subscriptions`, `cards` or `unusual`. Append `page 2` for the next ten rows. Week and month compare against the same elapsed portion of the previous calendar period, capped at month end. Other ranges compare with the immediately preceding equal number of days. Subscriptions include tagged purchases and estimated weekly or monthly repeats of the same merchant and amount. Unusual purchases are at least ₹5,000 and at least three times the prior 90 days' median purchase when available. Use `/money budget set 30000` to set a recurring monthly limit in rupees, `/money budget` to check progress or `/money budget clear` to remove it. Use `/money sync` to check missing connections or refreshes older than 48 hours. After the midnight report, the worker sends a correction if yesterday's net changes during the following day.

For unlinked accounts only, place a private UTF-8 `statements.csv` beside the snapshot (on the VM, owned by budugu-fold with mode 0640). Use the header `date,account,id,source,amount,merchant,category` and rows like `2026-12-24,Canara,txn1,bank,210.50,Shop,Groceries`. Use IST dates, a masked label, a stable unique transaction reference per account, bank or credit_card, positive INR purchases and negative refunds. Remove income, repayments, transfers and investments before import. Replace the file atomically with the full history. Duplicate account/reference pairs are counted once and conflicting rows cause an error. Only covered dates are included. Remove overlapping CSV rows if the account becomes linked to Fold.

For an always-on worker, run the snapshot script on the VM under a dedicated service account. Set `BUDUGU_FOLD_OAUTH_DIR` to an account-private directory containing a random 32-byte-or-longer encryption key in a file named `key`. Run the script once with `--authorize` and forward local TCP port 8769 to port 8769 on the VM over SSH. Open the resulting loopback link on the computer running that tunnel. The job can then run without `--authorize` and refresh its read-only grant. Save only successful snapshots atomically so failed refreshes leave the previous timestamp in place.
