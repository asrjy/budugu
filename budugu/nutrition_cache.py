"""Durable cache for stable, verified USDA references."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def lookup(path, food, fetch, refresh=False):
    if not isinstance(food,str) or not 2<=len(food.strip())<=160:
        raise ValueError('Provide a food name between 2 and 160 characters.')
    key=' '.join(food.casefold().split())
    with closing(sqlite3.connect(Path(path),timeout=15)) as db:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS nutrition_cache (food TEXT PRIMARY KEY, result TEXT NOT NULL, fetched REAL NOT NULL)')
            row=db.execute('SELECT result,fetched FROM nutrition_cache WHERE food=?',(key,)).fetchone()
            if not refresh and row and time.time()-row[1]<90*86400:
                return json.loads(row[0])
        result=fetch(food)
        with db:
            db.execute('INSERT INTO nutrition_cache VALUES (?,?,?) ON CONFLICT(food) DO UPDATE SET result=excluded.result,fetched=excluded.fetched',
                       (key,json.dumps(result),time.time()))
        return result
