"""Telegram entry points and delivery for the Spaced Sets integration."""
import json
import os
from datetime import datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import requests

from .clients import RemoteError

SETUP = "Set your study budget with /study setup WEEKDAY WEEKEND, in minutes. Zero makes it a rest day."
HELP = (
    "/study setup 20 40 · weekday and weekend minutes\n"
    "/study time 10 · change today's minutes\n"
    "/study focus SOURCE · focus for seven days\n"
    "/study pause SOURCE · exclude a source from suggestions\n"
    "/study resume SOURCE · restore suggestions\n"
    "/study new · choose an unseen card\n"
    "/study skip · finish for today\n"
    "/study later 19:00 · move today's check-in\n"
    "/study approve ID · apply a proposed card change"
)


def install(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(outbox)")}
    if "study_delivery" not in columns:
        db.execute("ALTER TABLE outbox ADD COLUMN study_delivery TEXT")


def configuration():
    url = os.environ.get("BUDUGU_SPACED_SETS_URL", "").rstrip("/")
    path = os.environ.get("BUDUGU_SPACED_SETS_TOKEN_FILE")
    if not path and os.environ.get("CREDENTIALS_DIRECTORY"):
        path = str(Path(os.environ["CREDENTIALS_DIRECTORY"]) / "spaced-sets-token")
    token = os.environ.get("BUDUGU_SPACED_SETS_TOKEN")
    if not token and path:
        try:
            token = Path(path).read_text().strip()
        except OSError:
            pass
    return (url, token) if url and token else None


def request(action, data=None, operation_id=None):
    config = configuration()
    if config is None:
        raise ValueError("Spaced Sets is not connected to Budugu.")
    url, token = config
    parsed = urlsplit(url)
    if not parsed.hostname or (parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}):
        raise ValueError("Spaced Sets requires HTTPS outside localhost.")
    try:
        response = requests.post(
            url + "/api/study", headers={"Authorization": f"Bearer {token}"},
            json={"action": action, "data": data or {}, "operation_id": operation_id or uuid4().hex},
            timeout=(2, 4), allow_redirects=False,
        )
        result = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise RemoteError("Spaced Sets is temporarily unavailable.") from exc
    if not response.ok:
        if response.status_code in (400, 404, 409) and isinstance(result.get("error"), str):
            raise ValueError(result["error"])
        raise RemoteError("Spaced Sets is temporarily unavailable.")
    for field in ("path", "all_path"):
        if field in result:
            result[field.replace("path", "url")] = url + result[field]
    for card in result.get("cards", []):
        card["url"] = url + card["path"]
    return result


def pending_cards():
    """Expose just the remaining study plan and review links to Agenda."""
    if not configuration():
        return {"status": "disconnected"}
    try:
        plan = request("plan")
        links = {"url": plan["url"], "all_url": plan["all_url"]}
        if not plan["configured"]:
            return {"status": "setup", **links}
        items = [] if plan["done"] else plan["items"]
        return {
            "status": "ready", **links, "due": plan["due"], "unseen": plan["unseen"],
            "items": [{"title": item["title"], "source": item.get("source"),
                       "unseen": item.get("unseen", False), "low": item["low"], "high": item["high"]}
                      for item in items],
        }
    except (RemoteError, ValueError, TypeError, KeyError, AttributeError):
        return {"status": "unavailable"}


def brief(plan):
    if not plan["configured"]:
        return SETUP
    if plan.get("new_did_not_fit"):
        lead = "No unseen card fits your remaining time."
    elif not plan["budget"]:
        lead = "Study · rest day"
    elif plan["stopped"] or plan["exhausted"] or (plan["done"] and plan["completed"]):
        lead = "Study · done for today"
    elif not plan["items"]:
        lead = "Study · no exercises fit today's plan" if plan["due"] or plan["unseen"] else "Study · all caught up"
    else:
        items = plan["items"]
        low, high = (sum(item[field] for item in items) for field in ("low", "high"))
        lines = [f"Study today · about {low}–{high} min"]
        for item in items[:5]:
            mode = "explain from memory" if item["mode"] == "explain" else "work through it"
            lines.append(f"{item['title'][:180]} · {mode} · {item['low']}–{item['high']} min")
        if len(items) > 5:
            lines.append(f"{len(items) - 5} more in Today")
        lead = "\n".join(lines)
    suffix = f"{plan['due']} reviews due · {plan['unseen']} unseen"
    if plan["focus"] or plan["paused"]:
        suffix += " · focus or pause applied"
    lines = [lead, suffix, f"Today {plan['url']}", f"All due {plan['all_url']}"]
    if plan["new_waiting"]:
        lines.append("Unseen work has been waiting. Use /study new to make room for one.")
    return "\n".join(lines)


def set_snooze(store, now, value):
    try:
        at = time.fromisoformat(value)
        if at.tzinfo or len(value) != 5:
            raise ValueError()
    except (TypeError, ValueError):
        raise ValueError("Use a local time such as 19:00.") from None
    when = datetime.combine(now.date(), at, now.tzinfo)
    if when <= now or at > time(22):
        raise ValueError("Choose a later time today, up to 22:00.")
    store.set("study_snooze", {"day": now.date().isoformat(), "at": value})
    return f"I’ll check again at {value} if there's still work and time."


def card_change(store, action, fields, operation_id, explicit):
    if action not in {"create", "edit"}:
        raise ValueError("Choose create or edit.")
    if explicit:
        return request(action, fields, operation_id)
    key = (operation_id or uuid4().hex).replace(":", "")[-12:]
    existing = store.get("study_draft:" + key)
    if existing:
        if existing["fields"] != fields or existing["action"] != action:
            raise ValueError("That draft ID is already in use.")
    else:
        store.set("study_draft:" + key, {"action": action, "fields": fields})
    return {"draft": key, "changes": fields, "approve": f"/study approve {key}"}


def render(store, args, now, operation_id=None):
    cmd, _, arg = args.strip().partition(" ")
    arg = arg.strip()
    try:
        if cmd == "help":
            return HELP
        if cmd == "later":
            if not configuration():
                raise ValueError("Spaced Sets is not connected to Budugu.")
            return set_snooze(store, now, arg)
        if cmd == "approve":
            draft = store.get("study_draft:" + arg)
            if not draft:
                raise ValueError("Study draft not found.")
            result = request(draft["action"], draft["fields"], "draft:" + arg)
            return f"Saved {result['title']} · {result['url']}"
        if cmd == "setup":
            values = arg.split()
            if len(values) != 2 or not all(value.isdecimal() for value in values):
                return SETUP
            fields = dict(zip(("weekday", "weekend"), map(int, values)))
            fields["timezone"] = getattr(now.tzinfo, "key", "Asia/Kolkata")
            return brief(request("setup", fields, operation_id))
        if cmd == "time":
            if not arg.isdecimal():
                return "Use /study time MINUTES."
            return brief(request("budget", {"minutes": int(arg)}, operation_id))
        if cmd in {"focus", "pause", "resume"}:
            return brief(request(cmd, {"source": arg}, operation_id))
        if cmd in {"new", "skip"}:
            return brief(request(cmd, operation_id=operation_id))
        return brief(request("plan")) if not cmd else HELP
    except (ValueError, RemoteError) as exc:
        return str(exc)


def tick(store, now):
    if not configuration() or not store.get("owner"):
        return
    day = now.date().isoformat()
    times = {"brief": "05:00", "check-in": "16:30"}
    snooze = store.get("study_snooze", {})
    if snooze.get("day") == day:
        times.pop("check-in")
        times["snooze"] = snooze["at"]
    for kind, at in times.items():
        target = datetime.combine(now.date(), time.fromisoformat(at), now.tzinfo)
        expires = target + timedelta(minutes=30)
        if not target <= now < expires:
            continue
        occurrence = day + ":" + kind + ":" + at
        if store.db.execute(
            "INSERT OR IGNORE INTO personal_runs VALUES (?,?,?)", ("study", occurrence, "{}")
        ).rowcount:
            body = {"day": day, "kind": kind, "at": at, "expires": expires.timestamp()}
            store.db.execute("INSERT INTO outbox(body,study_delivery) VALUES ('',?)",
                             (json.dumps(body),))


def delivery(store, metadata, now):
    """Return a message, drop a stale occurrence, or raise to retry a fresh lookup."""
    slot = json.loads(metadata)
    day, kind = slot["day"], slot["kind"]
    if day != now.date().isoformat() or slot["expires"] <= now.timestamp():
        return None
    snooze = store.get("study_snooze", {})
    if (kind == "check-in" and snooze.get("day") == day) or (
        kind == "snooze" and snooze != {"day": day, "at": slot["at"]}
    ):
        return None
    plan = request("plan")
    if not plan["configured"] or plan["day"] != day:
        return None
    if kind == "brief":
        return {"text": brief(plan), "disable_notification": True}
    if plan["done"] or plan["active"] or plan.get("studying") or not plan["items"]:
        return None
    item = plan["items"][0]
    left = plan["budget"] - plan["spent"]
    if item["high"] > left:
        return None
    return {"text": f"Have about {item['low']}–{item['high']} min for {item['title'][:180]}?"
                    f"\n{plan['url']}\n/study later 19:00 · /study skip"}
