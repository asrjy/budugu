"""Read Fold spending snapshots and queue the midnight report."""

import csv
import json
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import finance

SOURCES = {"bank": "Bank accounts", "credit_card": "Credit cards"}


def period(today, query):
    query = query.strip().lower()
    if query in ("", "today"):
        return today, today, "today"
    if query == "yesterday":
        day = today - timedelta(days=1)
        return day, day, "yesterday"
    if query == "week":
        return today - timedelta(days=today.weekday()), today, "this week"
    if query == "month":
        return today.replace(day=1), today, "this month"
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:\s+(?:to\s+)?(\d{4}-\d{2}-\d{2}))?", query)
    if not match:
        raise ValueError()
    first = date.fromisoformat(match[1])
    last = date.fromisoformat(match[2]) if match[2] else first
    if not first <= last <= today or (last - first).days >= 366:
        raise ValueError()
    label = first.isoformat() if last == first else f"{first.isoformat()} to {last.isoformat()}"
    return first, last, label


def load(now, snapshot_path):
    snapshot = json.loads(Path(snapshot_path).read_bytes())
    checked = datetime.fromisoformat(snapshot["checked"])
    if checked.tzinfo is None or not timedelta(0) <= now - checked <= timedelta(minutes=45):
        raise ValueError()
    return checked.astimezone(now.tzinfo), snapshot


def read_data(now, snapshot_path):
    checked, snapshot = load(now, snapshot_path)
    finance.statements(Path(snapshot_path).with_name("statements.csv"), snapshot.get("days", {}))
    return checked, snapshot


def render(now, snapshot_path, query="", *, closed=False, store=None):
    query = " ".join(query.lower().split())
    if query == "help":
        return finance.HELP
    if store is not None and (query.startswith("budget set") or query == "budget clear"):
        return finance.budget_command(store, query)
    page = 1
    match = re.search(r" page ([1-9][0-9]{0,4})$", query)
    if match:
        page = int(match[1])
        query = query[: match.start()]
    view = query.partition(" ")[0]
    if view in finance.VIEWS:
        query = query.partition(" ")[2]
    else:
        view = ""
    if view == "budget" and query not in ("", "month"):
        return "Use /money budget for this month."
    if not query and view in ("budget", "unusual"):
        query = "month"
    default_subscriptions = not query and view == "subscriptions"
    if default_subscriptions:
        query = f"{now.date() - timedelta(days=89)} to {now.date()}"
    try:
        first, last, label = period(now.date(), query)
    except ValueError:
        return finance.HELP
    if not snapshot_path:
        return "Fold spending is not connected."
    try:
        checked, snapshot = read_data(now, snapshot_path)
        if checked.date() < last or (closed and checked.date() <= last):
            raise ValueError()
        days = snapshot.get("days", {checked.date().isoformat(): snapshot.get("paisa")})
        if default_subscriptions and days:
            first = max(first, date.fromisoformat(min(days)))
            query = label = f"{first} to {last}"
        health = snapshot.get("health", [])
        issues = [a for a in health if a["status"] != "OK"]
        stamp = f"Fold checked {checked:%d %b %H:%M}"
        if view == "sync":
            lines = [stamp]
            for a in health:
                synced = (
                    datetime.fromisoformat(a["synced"]).astimezone(now.tzinfo) if a.get("synced") else None
                )
                lines.append(f"{a['name']} · {a['status']}" + (f" · {synced:%d %b %H:%M}" if synced else ""))
            return "\n".join(lines) if health else stamp + " · No account sync details."
        totals = dict.fromkeys(SOURCES, 0)
        accounts = {source: {} for source in SOURCES}
        for i in range((last - first).days + 1):
            key = (first + timedelta(days=i)).isoformat()
            if key not in days:
                return f"Fold history does not cover every date in {label}."
            for source in SOURCES:
                value = days[key][source]
                if type(value) is not int or value < 0:
                    raise ValueError()
                totals[source] += value
                remaining = value
                for name, amount in days[key].get("accounts", {}).get(source, {}).items():
                    if type(amount) is not int or not 0 <= amount <= remaining:
                        raise ValueError()
                    remaining -= amount
                    accounts[source][name] = accounts[source].get(name, 0) + amount
            if "entries" in days[key]:
                for source in SOURCES:
                    grouped = {}
                    for item in days[key]["entries"]:
                        if item["source"] not in SOURCES or type(item["amount"]) is not int:
                            raise ValueError()
                        if item["source"] == source and item["amount"] > 0:
                            name = item["account"]
                            grouped[name] = grouped.get(name, 0) + item["amount"]
                    if grouped != days[key]["accounts"][source] or sum(grouped.values()) != days[key][source]:
                        raise ValueError()
        rows = finance.entries(days, first, last)
        if rows is not None:
            body = finance.report(
                view,
                rows,
                days,
                first,
                last,
                query,
                label,
                store.get("money_budget") if store else None,
                page,
                closed,
            )
            if issues and (rows or not closed):
                body += f"\n{len(issues)} account(s) need attention · /money sync"
            if rows and not closed:
                body += "\n" + stamp
            return body
        if view:
            return "Transaction details unavailable for this period."
    except (AttributeError, OSError, csv.Error, InvalidOperation, ValueError, KeyError, TypeError):
        return "Fold spending data is unavailable or out of date."
    total = sum(totals.values())
    if not total:
        return f"No spending recorded in Fold for {label}."
    lines = [f"Fold spending · {label} · ₹{Decimal(total) / 100:,.2f}"]
    for source, group in SOURCES.items():
        if not totals[source]:
            continue
        named = accounts[source]
        lines.append(f"{group} · ₹{Decimal(totals[source]) / 100:,.2f}")
        for name, amount in sorted(named.items(), key=lambda item: (-item[1], item[0])):
            if amount:
                lines.append(f"  {name} · ₹{Decimal(amount) / 100:,.2f}")
        remainder = totals[source] - sum(named.values())
        if remainder > 0:
            lines.append(f"  Account details unavailable · ₹{Decimal(remainder) / 100:,.2f}")
    lines.append(f"Fold-linked accounts only · as of {checked:%d %b %H:%M}")
    return "\n".join(lines)


def daily_report(store, now):
    snapshot = os.environ.get("BUDUGU_FOLD_SNAPSHOT")
    today = now.date().isoformat()
    if not snapshot or not store.get("owner"):
        return
    sent = store.get("fold_midnight_report_day") == today
    if not sent and now.hour != 0:
        return
    yesterday = (now.date() - timedelta(days=1)).isoformat()
    try:
        csv_path = Path(snapshot).with_name("statements.csv")
        version = [
            Path(snapshot).stat().st_mtime_ns,
            csv_path.stat().st_mtime_ns if csv_path.exists() else 0,
            today,
        ]
        if sent and store.get("fold_reconciled") == version:
            return
        checked, data = read_data(now, snapshot)
        day = data.get("days", {}).get(yesterday)
        ready = checked.date() == now.date() and day is not None
    except (AttributeError, OSError, csv.Error, InvalidOperation, ValueError, KeyError, TypeError):
        ready = False
    if not ready and (sent or now.minute < 5):
        return
    body = render(now, snapshot, "yesterday", closed=True)
    if not sent:
        store.say(body)
        store.set("fold_midnight_report_day", today)
        store.set("fold_report", [yesterday, None])
    if ready and "entries" in day and "unavailable or out of date" not in body:
        total = finance.net(day["entries"])
        previous = store.get("fold_report")
        if sent and previous and previous[0] == yesterday and previous[1] != total:
            old = f" · previously {finance.cash(previous[1])}" if previous[1] is not None else ""
            store.say(f"Updated spending · {yesterday}{old}\n{body}")
        store.set("fold_report", [yesterday, total])
        store.set("fold_reconciled", version)
