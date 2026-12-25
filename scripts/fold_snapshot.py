# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.4.1", "keyring>=25,<26"]
# ///
"""Read Fold on the VM or Mac and export spending details in paisa."""

import asyncio
import hashlib
import json
import os
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

SERVER_URL = "https://mcp.fold.money/mcp"


def fold_auth():
    from mcp.client.oauth import BrowserAuth, FileOAuthStore, ServerSettings

    directory = os.environ.get("BUDUGU_FOLD_OAUTH_DIR")
    if not directory:
        sys.path.insert(0, os.environ.get("BUDUGU_FOLD_SCRIPTS", os.path.expanduser("~/Documents/Dev/money")))
        from fold_balance import fold_auth as mac_auth

        return mac_auth()

    async def prompt(url):
        if "--authorize" not in sys.argv:
            raise RuntimeError("Fold needs reauthorization.")
        print(url, file=sys.stderr, flush=True)

    root = Path(directory)
    store = FileOAuthStore(root / "tokens", encryption_key=(root / "key").read_text().strip())
    return BrowserAuth(
        "Budugu VM",
        store=store,
        redirect_uri="http://127.0.0.1:8769/{issuer_hash}/callback",
        server_settings={SERVER_URL: ServerSettings(scopes=["mcp:read", "offline_access"])},
        open_url=prompt,
    )


async def call_fold_tool(client, name, arguments):
    from mcp.types import TextContent

    result = await client.call_tool(name, arguments)
    if result.is_error:
        raise RuntimeError("Fold rejected its read request.")
    if isinstance(result.structured_content, dict):
        return result.structured_content
    if len(result.content) == 1 and isinstance(result.content[0], TextContent):
        return json.loads(result.content[0].text)
    raise RuntimeError("Unreadable Fold response.")


INDIA = ZoneInfo("Asia/Kolkata")


def fold_client():
    from mcp import Client

    return Client(SERVER_URL, auth=fold_auth())


def account_label(names, counts, source, identity):
    name = names.get((source, identity))
    if name and counts[source, name] == 1:
        return name
    fallback = "Unknown bank account" if source == "bank" else "Unknown card"
    if not identity:
        return name or fallback
    # Distinguish identical labels without exposing raw Fold identifiers.
    tag = hashlib.sha256(str(identity).encode()).hexdigest()[:8]
    return f"{name or fallback} #{tag}"


async def snapshot(now, previous=None, *, backfill=False, previous_health=()):
    day = now.date()
    first = day - timedelta(days=6 if previous and not backfill else 89)
    sources = ("bank", "credit_card")
    days = {
        (first + timedelta(days=i)).isoformat(): {
            **dict.fromkeys(sources, 0),
            "entries": [],
            "accounts": {source: {} for source in sources},
        }
        for i in range((day - first).days + 1)
    }
    filters = {
        "sources": list(sources),
        "exclude_non_cashflow": True,
        "limit": 100,
        "start_date": (first - timedelta(days=1)).isoformat(),
        "end_date": (day + timedelta(days=1)).isoformat(),
    }
    ids, cursors = set(), set()
    async with fold_client() as client:
        banks = (await call_fold_tool(client, "list_bank_accounts", {}))["accounts"] or []
        cards = (await call_fold_tool(client, "list_credit_cards", {}))["credit_cards"] or []
        names = {}
        health = []
        for source, rows, name_fields, mask in (
            ("bank", banks, ("bank_name",), "masked_number"),
            ("credit_card", cards, ("issuer_name", "card_name"), "card_last_four"),
        ):
            for item in rows:
                identity = item.get("id") or item.get("account_id")
                name = " ".join(
                    dict.fromkeys(str(item.get(field) or "").strip() for field in name_fields)
                ).strip()
                suffix = str(item.get(mask) or "")[-4:]
                if identity and name:
                    names[source, identity] = name + (
                        f" •{suffix}" if len(suffix) == 4 and suffix.isdecimal() else ""
                    )
                if not item.get("is_closed"):
                    synced = item.get("last_refreshed_at") or item.get("last_synced_at")
                    status = "sync unknown"
                    if item.get("is_pending_connection") or item.get("tracking") is False:
                        status = "connection needs attention"
                    elif synced:
                        age = now - datetime.fromisoformat(synced)
                        status = "stale" if age > timedelta(hours=48) else "OK"
                    health.append((source, identity, status, synced))
        counts = Counter((source, name) for (source, _), name in names.items())
        for source in sources:
            filters["sources"] = [source]
            filters.pop("cursor", None)
            cursors.clear()
            while True:
                page = await call_fold_tool(client, "list_transactions", filters)
                for row in page["transactions"] or []:
                    if row["id"] in ids or row["split_type"] == "CHILD" or row["excluded_from_cash_flow"]:
                        continue
                    stamp = datetime.fromisoformat(row["date"])
                    if stamp.tzinfo is None:
                        raise ValueError("Missing transaction time zone")
                    local_day = stamp.astimezone(INDIA).date().isoformat()
                    if local_day not in days:
                        continue
                    category = (row.get("category") or {}).get("name") or "Uncategorised"
                    if category.casefold() in {
                        "investment",
                        "investments",
                        "self transfer",
                        "internal transfer",
                        "credit bill",
                        "credit card payment",
                        "credit card repayment",
                    }:
                        continue
                    refund = row["type"].lower() == "credit"
                    if refund and not (
                        row.get("refund_group_id") or category.casefold() in {"refund", "return", "refunds"}
                    ):
                        continue
                    if not refund and row["type"].lower() != "debit":
                        continue
                    if row["currency"].upper() != "INR":
                        raise ValueError("Unsupported currency")
                    amount = Decimal(str(row["amount"]))
                    if row["source"].lower() != source:
                        continue
                    paisa = int((abs(amount) * 100).quantize(Decimal("1")))
                    label = account_label(names, counts, source, row.get("account_id"))
                    ids.add(row["id"])
                    if not paisa:
                        continue
                    days[local_day]["entries"].append(
                        {
                            "time": stamp.astimezone(INDIA).strftime("%H:%M"),
                            "source": source,
                            "account": label,
                            "amount": -paisa if refund else paisa,
                            "merchant": " ".join((row.get("merchant_name") or "Unknown merchant").split())[
                                :64
                            ],
                            "category": " ".join(category.split())[:48],
                        }
                    )
                    if refund:
                        continue
                    days[local_day][source] += paisa
                    breakdown = days[local_day]["accounts"][source]
                    breakdown[label] = breakdown.get(label, 0) + paisa
                cursor = page["next_cursor"]
                if not cursor:
                    break
                if cursor in cursors:
                    raise ValueError("Repeated Fold page")
                cursors.add(cursor)
                filters["cursor"] = cursor
    cutoff = (day - timedelta(days=365)).isoformat()
    retained = {key: value for key, value in (previous or {}).items() if cutoff <= key < first.isoformat()}

    def reference(src, key):
        return hashlib.sha256(f"{src}:{key}".encode()).hexdigest()[:20]

    accounts = [
        {
            "ref": reference(src, key),
            "name": account_label(names, counts, src, key),
            "status": status,
            "synced": synced,
        }
        for src, key, status, synced in health
    ]
    known = {reference(src, key) for src, key in names}
    accounts.extend(
        dict(a, status="missing from Fold") for a in previous_health if a.get("ref") and a["ref"] not in known
    )
    return {
        "health": accounts,
        "checked": now.astimezone(UTC).isoformat(),
        "paisa": {s: days[day.isoformat()][s] for s in sources},
        "days": {**retained, **days},
    }


if __name__ == "__main__":
    try:
        filename = os.environ.get("BUDUGU_FOLD_OUTPUT")
        saved = {}
        if filename and Path(filename).is_file():
            saved = json.loads(Path(filename).read_bytes())
        previous = saved.get("days")
        backfill = "--backfill" in sys.argv or not any("entries" in d for d in (previous or {}).values())
        result = asyncio.run(
            asyncio.wait_for(
                snapshot(
                    datetime.now(INDIA), previous, backfill=backfill, previous_health=saved.get("health", [])
                ),
                timeout=300 if "--authorize" in sys.argv else 40,
            )
        )
        payload = json.dumps(result)
        if filename:
            with tempfile.NamedTemporaryFile(dir=Path(filename).parent, mode="w", delete=False) as target:
                target.write(payload)
                target.flush()
                os.fchmod(target.fileno(), 0o640)
                os.replace(target.name, filename)
        else:
            print(payload)
    except Exception:
        sys.exit("Fold snapshot refresh failed.")
