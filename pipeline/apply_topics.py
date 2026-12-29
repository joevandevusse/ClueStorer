"""
Put reviewed topics into category_mappings.

    python pipeline/apply_topics.py build/topics/final.jsonl              # dry run: checks, then rolls back
    python pipeline/apply_topics.py build/topics/final.jsonl --apply      # for real
        [--rename "Old Topic=New Topic" ...]                              # also move past results

The file has one {"category": ..., "new": topic} per line. Everything happens in
one transaction. The old rows are kept in category_mappings_before_<stamp> and
user_stats_before_<stamp>; the undo statements are printed at the end.
"""

import argparse
import json
import os
import sys
from datetime import datetime

import psycopg2
from psycopg2.extras import execute_values

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file")
    parser.add_argument("--rename", action="append", default=[], metavar="OLD=NEW")
    parser.add_argument("--apply", action="store_true", help="commit (default is a dry run)")
    parser.add_argument("--dsn", default="dbname=jeopardy", help="libpq connection string")
    args = parser.parse_args()

    with open(os.path.join(HERE, "topics.json"), encoding="utf-8") as f:
        topics = set(json.load(f))
    with open(args.file, encoding="utf-8") as f:
        records = [json.loads(line) for line in f]
    mapping = {r["category"]: r["new"] for r in records}
    renames = dict(r.split("=", 1) for r in args.rename)
    unknown = (set(mapping.values()) | set(renames.values())) - topics
    if unknown or len(mapping) != len(records):
        sys.exit(f"Bad input: unknown topics {sorted(unknown)}, {len(records) - len(mapping)} repeated categories")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    conn = psycopg2.connect(args.dsn)
    cur = conn.cursor()

    def one(sql, params=None):
        cur.execute(sql, params)
        return cur.fetchone()[0]

    cur.execute("LOCK TABLE category_mappings, user_stats IN SHARE ROW EXCLUSIVE MODE")
    results_before = one("SELECT count(*) FROM user_stats")
    for table in ("category_mappings", "user_stats"):
        cur.execute(f"CREATE TABLE {table}_before_{stamp} AS TABLE {table}")
    # Mappings for categories that aren't in the file are kept, and caught below if their topic is gone.
    execute_values(cur, """
        INSERT INTO category_mappings (jeopardy_category, canonical_topic) VALUES %s
        ON CONFLICT (jeopardy_category) DO UPDATE SET canonical_topic = EXCLUDED.canonical_topic
    """, list(mapping.items()), page_size=5000)
    for old, new in renames.items():
        cur.execute("UPDATE user_stats SET canonical_topic = %s WHERE canonical_topic = %s", (new, old))
        print(f"  {cur.rowcount} results: {old} -> {new}")

    # Results that know their clue simply follow it to its new topic (migration 6).
    cur.execute("""
        UPDATE user_stats s SET canonical_topic = m.canonical_topic
        FROM clues_java c JOIN category_mappings m ON m.jeopardy_category = c.category
        WHERE c.id = s.clue_id AND s.canonical_topic <> m.canonical_topic
    """)
    print(f"  {cur.rowcount} results moved with their clue")

    names = sorted(topics)
    problems = {
        "clues without a topic": one("""SELECT count(*) FROM clues_java c WHERE NOT EXISTS
            (SELECT 1 FROM category_mappings m WHERE m.jeopardy_category = c.category)"""),
        "categories with a topic not in topics.json": one(
            "SELECT count(*) FROM category_mappings WHERE canonical_topic <> ALL(%s)", (names,)),
        "results with a topic not in topics.json": one(
            "SELECT count(*) FROM user_stats WHERE canonical_topic <> ALL(%s)", (names,)),
        "results lost or added": abs(one("SELECT count(*) FROM user_stats") - results_before),
    }
    for name, count in problems.items():
        print(f"  {name}: {count}")
    print(f"  {one('SELECT count(*) FROM category_mappings'):,} categories in "
          f"{one('SELECT count(DISTINCT canonical_topic) FROM category_mappings')} topics")

    if any(problems.values()):
        conn.rollback()
        sys.exit("Rolled back: nothing changed.")
    if not args.apply:
        conn.rollback()
        print("Dry run passed; nothing changed. Add --apply to save.")
        return
    conn.commit()
    print(f"""Saved. To undo:
  BEGIN;
  DELETE FROM category_mappings;
  INSERT INTO category_mappings SELECT * FROM category_mappings_before_{stamp};
  UPDATE user_stats s SET canonical_topic = b.canonical_topic FROM user_stats_before_{stamp} b WHERE b.id = s.id;
  COMMIT;""")


if __name__ == "__main__":
    main()
