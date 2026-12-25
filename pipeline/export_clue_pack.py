"""
Clue pack export — Android app, phase 1.

Writes the clues the Android app plays into a SQLite file ("clue pack") that the
app bundles as an asset and opens with Room's createFromAsset. See
JeopardyClueStudy/docs/ANDROID_APP_PLAN.md.

Two modes:
  Default      clues_java JOIN category_mappings: each clue gets its canonical
               topic. Clues whose category has no mapping are left out and
               counted in the summary.
  --no-topics  clues_java only; every clue gets the placeholder topic
               "All topics" and the pack is marked temporary, so the app hides
               Tracking. For building the app before the real database is at hand.

Requirements:
    pip install psycopg2-binary

Connection (same environment variables as the other pipeline scripts):
    DB_URL (host/dbname, e.g. localhost/jeopardy; a jdbc:postgresql:// prefix is
    accepted), DB_USER, DB_PASSWORD
  or --dsn "<libpq connection string>", e.g. --dsn "dbname=joevandevusse"

Usage:
    python pipeline/export_clue_pack.py                      # Season 30+ with topics
    python pipeline/export_clue_pack.py --no-topics --dsn "dbname=joevandevusse"
"""

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

import psycopg2

# Must equal the Room database version in the Android app. Room reads it from
# SQLite's user_version and refuses (or tries to migrate) a pack that differs.
PACK_FORMAT = 1

PLACEHOLDER_TOPIC = "All topics"
DEFAULT_FROM_DATE = "2013-09-09"   # first air date of Season 30
DEFAULT_OUT       = os.path.join(os.path.dirname(__file__), "..", "build", "clue-pack", "clues.db")
BATCH_SIZE        = 5000

# Written exactly as Room will expect it: column names, types, NOT NULL and the
# index name must match the app's ClueEntity / MetaEntity definitions.
SCHEMA = """
CREATE TABLE clues (
  id              TEXT NOT NULL PRIMARY KEY,
  question        TEXT NOT NULL,
  answer          TEXT NOT NULL,
  category        TEXT NOT NULL,
  canonical_topic TEXT NOT NULL,
  clue_value      TEXT,
  round           TEXT,
  game_date       TEXT
);
CREATE INDEX idx_clues_topic_date ON clues (canonical_topic, game_date);
CREATE TABLE meta (
  key   TEXT NOT NULL PRIMARY KEY,
  value TEXT NOT NULL
);
"""

SELECT_WITH_TOPICS = """
    SELECT c.id, c.question, c.answer, c.category, cm.canonical_topic,
           c.clue_value, c.round, c.game_date
    FROM clues_java c
    JOIN category_mappings cm ON c.category = cm.jeopardy_category
    WHERE c.game_date >= %s
    ORDER BY c.game_date, c.id
"""

SELECT_NO_TOPICS = """
    SELECT c.id, c.question, c.answer, c.category, %s AS canonical_topic,
           c.clue_value, c.round, c.game_date
    FROM clues_java c
    WHERE c.game_date >= %s
    ORDER BY c.game_date, c.id
"""

COUNT_UNMAPPED = """
    SELECT COUNT(*), COUNT(DISTINCT c.category)
    FROM clues_java c
    LEFT JOIN category_mappings cm ON c.category = cm.jeopardy_category
    WHERE c.game_date >= %s AND cm.jeopardy_category IS NULL
"""


def parse_args():
    p = argparse.ArgumentParser(description="Export the Android clue pack (SQLite).")
    p.add_argument("--from-date", default=DEFAULT_FROM_DATE,
                   help=f"earliest air date to include, YYYY-MM-DD (default {DEFAULT_FROM_DATE}, Season 30)")
    p.add_argument("--no-topics", action="store_true",
                   help=f"skip category_mappings; topic '{PLACEHOLDER_TOPIC}' for all; marks the pack temporary")
    p.add_argument("--dsn", help="libpq connection string; overrides DB_URL / DB_USER / DB_PASSWORD")
    p.add_argument("--out", default=DEFAULT_OUT, help="output file (default build/clue-pack/clues.db)")
    return p.parse_args()


def connect(dsn):
    if dsn:
        return psycopg2.connect(dsn)
    try:
        url  = os.environ["DB_URL"].removeprefix("jdbc:postgresql://")
        user = os.environ["DB_USER"]
        pw   = os.environ["DB_PASSWORD"]
    except KeyError as e:
        sys.exit(f"Missing environment variable {e}. Set DB_URL, DB_USER and DB_PASSWORD, or pass --dsn.")
    return psycopg2.connect(f"postgresql://{user}:{pw}@{url}")


def main():
    args = parse_args()
    out  = os.path.abspath(args.out)
    tmp  = out + ".tmp"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if os.path.exists(tmp):
        os.remove(tmp)

    pg  = connect(args.dsn)
    cur = pg.cursor(name="clue_export")   # server-side cursor: streams rows
    cur.itersize = BATCH_SIZE

    unmapped = None
    if args.no_topics:
        cur.execute(SELECT_NO_TOPICS, (PLACEHOLDER_TOPIC, args.from_date))
    else:
        with pg.cursor() as c:
            c.execute(COUNT_UNMAPPED, (args.from_date,))
            unmapped = c.fetchone()
        cur.execute(SELECT_WITH_TOPICS, (args.from_date,))

    lite = sqlite3.connect(tmp)
    lite.executescript(SCHEMA)

    written = 0
    while True:
        rows = cur.fetchmany(BATCH_SIZE)
        if not rows:
            break
        lite.executemany("INSERT INTO clues VALUES (?,?,?,?,?,?,?,?)", rows)
        written += len(rows)
    cur.close()
    pg.close()

    if written == 0:
        lite.close()
        os.remove(tmp)
        sys.exit(f"No clues found on or after {args.from_date}; nothing written.")

    meta = {
        "pack_format": str(PACK_FORMAT),
        "built_at":    datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "from_date":   args.from_date,
        "row_count":   str(written),
        "temporary":   "true" if args.no_topics else "false",
    }
    lite.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    lite.execute(f"PRAGMA user_version = {PACK_FORMAT}")
    lite.commit()
    lite.execute("VACUUM")
    lite.close()
    os.replace(tmp, out)

    report(out, written, unmapped, args)


def report(path, written, unmapped, args):
    db = sqlite3.connect(path)
    (count,) = db.execute("SELECT COUNT(*) FROM clues").fetchone()
    first, last = db.execute("SELECT MIN(game_date), MAX(game_date) FROM clues").fetchone()
    rounds = db.execute("SELECT round, COUNT(*) FROM clues GROUP BY round ORDER BY 2 DESC").fetchall()
    topics = db.execute(
        "SELECT canonical_topic, COUNT(*) FROM clues GROUP BY canonical_topic ORDER BY 2 DESC").fetchall()

    print(f"\nWrote {path}")
    print(f"  {os.path.getsize(path) / 1_000_000:.1f} MB, {count:,} clues"
          f"{'' if count == written else f' (expected {written:,}!)'}, aired {first} to {last}")
    print(f"  Mode: {'temporary, no topics' if args.no_topics else 'with topics'}")
    print("  Rounds: " + ", ".join(f"{r} {n:,}" for r, n in rounds))
    if unmapped is not None:
        print(f"  Left out, no topic mapping: {unmapped[0]:,} clues in {unmapped[1]:,} categories")
    print(f"  Topics ({len(topics)}):")
    for t, n in topics:
        print(f"    {n:>8,}  {t}")

    # How long the app's clue query takes: 20 random clues, all topics and the biggest topic.
    def timed(sql, params=()):
        best = float("inf")
        for _ in range(5):
            t0 = time.perf_counter()
            db.execute(sql, params).fetchall()
            best = min(best, time.perf_counter() - t0)
        return best * 1000

    q_all   = "SELECT * FROM clues WHERE game_date >= ? ORDER BY RANDOM() LIMIT 20"
    q_topic = "SELECT * FROM clues WHERE canonical_topic = ? AND game_date >= ? ORDER BY RANDOM() LIMIT 20"
    print("  Random 20 clues (best of 5, on this computer; a phone is slower):")
    print(f"    all topics:  {timed(q_all, (args.from_date,)):.1f} ms")
    print(f"    {topics[0][0]}: {timed(q_topic, (topics[0][0], args.from_date)):.1f} ms")
    db.close()


if __name__ == "__main__":
    main()
