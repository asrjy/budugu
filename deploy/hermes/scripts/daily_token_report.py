#!/usr/bin/env python3
"""Daily Hermes token statistics and actual OpenRouter key spend."""

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


def profile():
    return Path(os.environ.get('HERMES_HOME') or Path.home()/'.hermes')


def ordinal(n):
    suffix = 'th' if 10<=n%100<=20 else {1:'st',2:'nd',3:'rd'}.get(n%10,'th')
    return f'{n}{suffix}'


def fmt(n):
    if n>=1_000_000:
        return f'{n/1_000_000:.2f}M'
    if n>=1_000:
        return f'{n/1_000:.0f}k'
    return str(n)


def day_stats(conn,day,zone):
    start = dt.datetime.combine(day,dt.time.min,tzinfo=zone)
    end = start+dt.timedelta(days=1)
    row = conn.execute(
        """SELECT count(*), coalesce(sum(message_count),0), coalesce(sum(tool_call_count),0),
                  coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0),
                  coalesce(sum(cache_read_tokens),0), coalesce(sum(cache_write_tokens),0)
           FROM sessions WHERE started_at >= ? AND started_at < ?""",
        (start.timestamp(),end.timestamp()),
    ).fetchone()
    sessions,msgs,tools,tin,tout,cr,cw = row
    return dict(sessions=sessions,msgs=msgs,tools=tools,input=tin,output=tout,
                cache_read=cr,cache_write=cw,total=tin+tout+cr+cw)


def spend_lines(home):
    try:
        secret = (home/'bridge.key').read_text().strip()
        url = os.environ.get('BUDUGU_BRIDGE_URL','http://127.0.0.1:18769').rstrip('/')
        request = Request(url+'/v1/key',headers={'Authorization':'Bearer '+secret})
        with urlopen(request,timeout=18) as response:
            data = json.load(response)['data']
        daily = data['usage_daily']
        monthly = data['usage_monthly']
        lines = [
            f"OpenRouter billed (UTC): today ${daily:.4f} · month ${monthly:.4f}",
        ]
        remaining = data.get('limit_remaining')
        if remaining is not None:
            lines.append(f'Key allowance remaining: ${remaining:.4f}')
        return lines
    except (OSError,URLError,ValueError,KeyError,TypeError):
        return ['OpenRouter billed spend: currently unavailable.']


def main():
    home = profile()
    zone = ZoneInfo(os.environ.get('HERMES_TIMEZONE') or os.environ.get('BUDUGU_TIMEZONE') or 'UTC')
    today = dt.datetime.now(zone).date()
    days = [today-dt.timedelta(days=i) for i in range(6,-1,-1)]
    with sqlite3.connect(f"file:{home/'state.db'}?mode=ro",uri=True) as conn:
        stats = {d:day_stats(conn,d,zone) for d in days}
    current = stats[today]
    lines = [f"📊 Tokens — {today:%a %d %b}"]
    if current['total']==0:
        lines.append('0 tokens today (nothing ran).')
    else:
        window = [stats[d]['total'] for d in days]
        rank = sorted(window,reverse=True).index(current['total'])+1
        avg = sum(window)/len(window)
        lines += [
            f"Total: {fmt(current['total'])}  ({current['sessions']} sessions, {current['tools']} tool calls)",
            f"· input {fmt(current['input'])} · output {fmt(current['output'])} · "
            f"cache read {fmt(current['cache_read'])} · cache write {fmt(current['cache_write'])}",
            f"Rank: {ordinal(rank)} busiest of the last 7 days (7-day avg {fmt(int(avg))}/day)",
            'Prev 6 days: '+' · '.join(f"{d:%d %b} {fmt(stats[d]['total'])}" for d in days[:-1]),
        ]
    print('\n'.join(lines+spend_lines(home)))


if __name__=='__main__':
    main()
