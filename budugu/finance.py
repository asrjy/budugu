"""On-demand analysis of the owner's local spending snapshot."""

import csv
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

VIEWS = {
    "transactions",
    "categories",
    "merchants",
    "compare",
    "subscriptions",
    "cards",
    "unusual",
    "budget",
    "sync",
}
HELP = """Use /money [view] [period]
Views: transactions, categories, merchants, compare, subscriptions, cards, unusual, budget, sync
Periods: today, yesterday, week, month, YYYY-MM-DD or YYYY-MM-DD to YYYY-MM-DD
/money transactions yesterday
/money categories month
/money budget set 30000 or /money budget clear
/money subscriptions uses up to 90 days by default. Budget and unusual default to this month.
Append page 2 for more results."""


def cash(amount):
    return f"₹{Decimal(amount) / 100:,.2f}"


def budget_command(store, query):
    if query == "budget clear":
        store.set("money_budget", None)
        return "Monthly budget cleared."
    match = re.fullmatch(r"budget set ([0-9]{1,9}(?:\.[0-9]{1,2})?)", query)
    if not match or Decimal(match[1]) <= 0:
        return "Use /money budget set 30000 or /money budget clear."
    amount = int(Decimal(match[1]) * 100)
    store.set("money_budget", amount)
    return f"Monthly budget set to {cash(amount)}."


def statements(path, days):
    """Only explicitly prepared rows for accounts absent from Fold."""
    if not path.exists():
        return
    seen = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = (row["account"], row["id"])
            if not all(key) or row["source"] not in ("bank", "credit_card"):
                raise ValueError()
            if key in seen and seen[key] != row:
                raise ValueError()
            seen[key] = row
    for row in seen.values():
        day = days.get(date.fromisoformat(row["date"]).isoformat())
        if not day or "entries" not in day:
            continue
        amount = Decimal(row["amount"]) * 100
        if not amount.is_finite() or not amount or amount != int(amount):
            raise ValueError()
        source = row["source"]
        name = "CSV · " + row["account"][:60]
        day["entries"].append(
            dict(
                account=name,
                source=source,
                time="—",
                amount=int(amount),
                merchant=row["merchant"][:64] or "Unknown merchant",
                category=row["category"][:48] or "Uncategorised",
            )
        )
        if amount > 0:
            day[source] += int(amount)
            group = day["accounts"][source]
            group[name] = group.get(name, 0) + int(amount)


def entries(days, start, end):
    result = []
    for i in range((end - start).days + 1):
        day = (start + timedelta(days=i)).isoformat()
        if "entries" not in days.get(day, {}):
            return None
        result.extend(dict(row, day=day) for row in days[day]["entries"])
    return result


def net(rows):
    return sum(r["amount"] for r in rows)


def comparison(days, first, last, query, total):
    span = timedelta(days=(last - first).days + 1)
    end = first - timedelta(days=1)
    start = first - span
    if query == "week":
        start = first - timedelta(days=7)
        end = last - timedelta(days=7)
    elif query == "month":
        start = end.replace(day=1)
        end = min(end, start + span - timedelta(days=1))
    previous = entries(days, start, end)
    if previous is None:
        return "Previous period unavailable."
    before = net(previous)
    change = total - before
    percent = f" ({change / before:+.1%})" if before > 0 else ""
    return f"{start} to {end} · {cash(before)}\nChange · {cash(change)}{percent}"


def recurring(history):
    groups = defaultdict(list)
    for r in history:
        if r["amount"] > 0 and r["merchant"] != "Unknown merchant":
            groups[r["merchant"].casefold(), r["amount"]].append(date.fromisoformat(r["day"]))
    for key, dates in groups.items():
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        if gaps and (
            all(26 <= gap <= 35 for gap in gaps) or len(gaps) >= 2 and all(6 <= gap <= 8 for gap in gaps)
        ):
            yield key


def report(view, rows, days, first, last, query, label, budget, page, brief):
    if view == "cards":
        rows = [r for r in rows if r["source"] == "credit_card"]
    debits = [r for r in rows if r["amount"] > 0]
    total = net(rows)
    gross = net(debits)
    heading = f"{view.title() or 'Spending'} · {label}"
    if view == "budget":
        if not budget:
            return "Set your monthly budget with /money budget set 30000."
        return f"{heading}\n{cash(total)} of {cash(budget)} ({total / budget:.1%})\n{cash(abs(budget - total))} {'left' if total <= budget else 'over budget'}"
    if not rows and view != "compare":
        return f"No {'card ' if view == 'cards' else ''}spending recorded for {label}."
    lines = [f"{heading} · {cash(total)} net"]
    if gross != total or view == "compare":
        lines.append(f"Gross {cash(gross)} · Refunds {cash(gross - total)}")
    if view == "compare" or not view and not brief:
        lines.append(comparison(days, first, last, query, total))
        lines.append(f"Daily average · {cash(round(Decimal(total) / ((last - first).days + 1)))}")
    items = []
    if view in ("transactions", "subscriptions", "unusual"):
        if view == "subscriptions":
            history = (
                entries(days, max(date.fromisoformat(min(days)), min(first, last - timedelta(days=89))), last)
                or rows
            )
            candidates = set(recurring(history))
            rows = [
                r
                for r in debits
                if r["category"].lower() in ("subscription", "subscriptions")
                or (r["merchant"].casefold(), r["amount"]) in candidates
            ]
            lines = [heading, "Tagged subscriptions and estimated recurring payments"]
        elif view == "unusual":
            sample = [
                r["amount"]
                for d, day in days.items()
                if first - timedelta(days=90) <= date.fromisoformat(d) < first
                for r in day.get("entries", [])
                if r["amount"] > 0
            ]
            threshold = max(500000, int(3 * median(sample))) if sample else 500000
            rows = [r for r in debits if r["amount"] >= threshold]
            lines = [heading, f"Purchases of {cash(threshold)} or more"]
        if view != "transactions":
            lines.append(f"{len(rows)} matches · {cash(net(rows))}")
        for r in sorted(rows, key=lambda r: (r["day"], r["time"]), reverse=True):
            items.append(
                f"{r['day']} {r['time']} · {cash(r['amount'])}\n{r['merchant']} · {r['category']} · {r['account']}"
            )
    elif view in ("categories", "merchants"):
        key = "merchant" if view == "merchants" else "category"
        grouped = Counter()
        for r in rows:
            grouped[r[key]] += r["amount"]
        items = [f"{k} · {cash(v)}" for k, v in grouped.most_common()]
    elif view in ("", "cards"):
        for src, title in [("bank", "Bank accounts"), ("credit_card", "Credit cards")]:
            grouped = Counter()
            for r in rows:
                if r["source"] == src:
                    grouped[r["account"]] += r["amount"]
            if grouped:
                lines.append(f"{title} · {cash(sum(grouped.values()))}")
                lines.extend(f"  {k} · {cash(v)}" for k, v in grouped.most_common())
        if not brief and debits:
            categories = Counter()
            for r in debits:
                categories[r["category"]] += r["amount"]
            lines.append("Top categories · gross")
            lines.extend(f"{k} · {cash(v)}" for k, v in categories.most_common(5))
    if items:
        offset = (page - 1) * 10
        if offset >= len(items):
            return "No results on that page."
        lines.extend(items[offset : offset + 10])
        if len(items) > 10:
            lines.append(
                f"Page {page}/{(len(items) + 9) // 10} · /money {view} {query} page {'1' if offset + 10 >= len(items) else page + 1}"
            )
    return "\n".join(lines)
