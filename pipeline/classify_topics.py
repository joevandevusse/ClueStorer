"""
Sort Jeopardy categories into the fixed study topics in topics.json.

Unlike normalize_categories.py, this shows Claude a few sample clues with each
category name, only accepts topics that are on the list, and never writes to
the database: proposals go to a JSON Lines file (and a CSV) for review.

    python pipeline/classify_topics.py --pilot        # 200 categories, to check quality and cost
    python pipeline/classify_topics.py --new          # only categories without a topic (after loading new clues)
    python pipeline/classify_topics.py                # every category, about $5

Re-running continues where the output file left off. Once the CSV looks right,
save the topics with apply_topics.py and the matching .jsonl file.

Setup: pip install -r pipeline/requirements.txt (Python 3.10+), then sign in with
`ant auth login` or set ANTHROPIC_API_KEY.
"""

import argparse
import csv
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import anthropic
import psycopg2

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "..", "build", "topics")
MODEL = "claude-haiku-5-5"
PRICE_IN, PRICE_OUT = 0.10, 0.50  # USD per million tokens, prompts up to 100K tokens
BATCH_SIZE = 20
WORKERS = 24
SAMPLE_CLUES = 5

with open(os.path.join(HERE, "topics.json"), encoding="utf-8") as f:
    TOPICS = json.load(f)

SYSTEM = """You sort Jeopardy! categories into study topics for a trivia study app. \
Someone studying a topic should find clues there that test knowledge of that topic.

Topics:
%s

How to decide:
- Judge by what a contestant needs to know to answer the sample clues. Category names are often puns, \
so when the name and the clues disagree, trust the clues.
- Choose the most specific topic that covers most of the clues. One or two clues are not enough: \
never pick a topic because of a single clue.
- When the name plainly states a subject ("LITERATURE", "FAMOUS TRIALS"), use that subject even if the \
sample clues wander.
- For history, a country or region topic beats a century topic.
- Choose "Wordplay & Puzzles" only when the letter or word trick is the main way to reach the answer. \
If the trick is just a hint and the clues are about one subject, choose that subject.
- Letters or a word in quotation marks in the name ("GO", "BAD" LANGUAGE) usually mean every \
response contains them. If the responses do and the clues span unrelated subjects, that is "Wordplay & Puzzles".
- Otherwise, choose "General Knowledge" when the clues span unrelated subjects.

Each category has a number. Return every number exactly once with its topic.""" % (
    "\n".join(f"- {name}: {about}" for name, about in TOPICS.items()))

SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "topic": {"type": "string", "enum": list(TOPICS)},
                },
                "required": ["n", "topic"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

# As on the show, "answer" is the clue that is read out and "question" is the response.
ALL_SQL = """
WITH ranked AS (
  SELECT category, question, answer,
         ROW_NUMBER() OVER (PARTITION BY category ORDER BY md5(id)) AS rn,
         COUNT(*)     OVER (PARTITION BY category)                  AS clues
  FROM clues_java
)
SELECT r.category, m.canonical_topic, r.clues,
       json_agg(json_build_array(r.answer, r.question) ORDER BY r.rn)
FROM ranked r LEFT JOIN category_mappings m ON m.jeopardy_category = r.category
WHERE r.rn <= %s
GROUP BY 1, 2, 3
ORDER BY md5(r.category)
"""


def pilot(rows):
    """200 categories: suspected mistakes, new ones, and a random mix. Order is already pseudo-random."""
    def words(row):
        return set(row[0].replace("'", " ").split())
    royal, picked, seen = {"KING", "KINGS", "QUEEN", "QUEENS", "ROYAL", "ROYALS", "ROYALTY"}, [], set()
    groups = [
        ("law", 50, lambda r: r[1] == "Law & Criminal Justice"),
        ("royal-in-math", 15, lambda r: r[1] == "Mathematics & Geometry" and words(r) & royal),
        ("science-in-other", 15, lambda r: r[1] == "Other" and "SCIENCE" in words(r)),
        ("new", 40, lambda r: r[1] is None),
        ("random", 80, lambda r: r[1] not in (None, "Law & Criminal Justice")),
    ]
    for name, size, wanted in groups:
        chosen = [r for r in rows if r[0] not in seen and wanted(r)][:size]
        seen.update(r[0] for r in chosen)
        picked += [(r, name) for r in chosen]
    return picked


def classify(client, batch):
    """Returns ({category: topic}, usage). Anything missing or invalid is left out and retried on the next run."""
    lines = []
    for n, (row, _) in enumerate(batch, 1):
        lines.append(f"{n}. {row[0]}")
        lines += [f"   - Clue: {clue} | Response: {response}" for clue, response in row[3]]
    response = client.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": "\n".join(lines)}],
    )
    if response.stop_reason != "end_turn":
        print(f"  batch skipped: {response.stop_reason}", file=sys.stderr)
        return {}, response.usage
    text = next(b.text for b in reversed(response.content) if b.type == "text")
    results = json.loads(text)["results"]
    numbers = [r["n"] for r in results]
    found = {
        batch[r["n"] - 1][0][0]: r["topic"] for r in results
        if 1 <= r["n"] <= len(batch) and numbers.count(r["n"]) == 1 and r["topic"] in TOPICS
    }
    return found, response.usage


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--pilot", action="store_true", help="only sort a 200-category test sample")
    which.add_argument("--new", action="store_true", help="only sort categories that have no topic yet")
    parser.add_argument("--dsn", default="dbname=jeopardy", help="libpq connection string")
    args = parser.parse_args()

    conn = psycopg2.connect(args.dsn)
    conn.set_session(readonly=True)
    with conn.cursor() as cur:
        cur.execute(ALL_SQL, (SAMPLE_CLUES,))
        rows = cur.fetchall()
    conn.close()
    if args.pilot:
        name, todo = "pilot", pilot(rows)
    elif args.new:
        name, todo = "new", [(r, "new") for r in rows if r[1] is None]
    else:
        name, todo = "proposed", [(r, "all") for r in rows]

    os.makedirs(OUT_DIR, exist_ok=True)
    base = os.path.join(OUT_DIR, name)
    done = {}
    if os.path.exists(base + ".jsonl"):
        with open(base + ".jsonl", encoding="utf-8") as f:
            done = {r["category"]: r for r in map(json.loads, f)}
        # Drop leftovers from an earlier run: categories not being sorted now, or topics since removed.
        wanted = {t[0][0] for t in todo}
        done = {c: r for c, r in done.items() if c in wanted and r["new"] in TOPICS}
        with open(base + ".jsonl", "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in done.values())
    remaining = [t for t in todo if t[0][0] not in done]
    print(f"{len(todo):,} categories, {len(remaining):,} to do")

    client = anthropic.Anthropic(max_retries=5)
    batches = [remaining[i:i + BATCH_SIZE] for i in range(0, len(remaining), BATCH_SIZE)]
    tokens_in = tokens_out = failed = 0
    lock = threading.Lock()
    with open(base + ".jsonl", "a", encoding="utf-8") as out, ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(classify, client, b): b for b in batches}
        for i, future in enumerate(as_completed(futures), 1):
            try:
                found, usage = future.result()
            except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except (anthropic.APIError, json.JSONDecodeError) as e:
                failed += 1
                print(f"  batch failed: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
                continue
            with lock:
                tokens_in += usage.input_tokens
                tokens_out += usage.output_tokens
                for row, group in futures[future]:
                    if row[0] in found:
                        record = {"category": row[0], "old": row[1], "new": found[row[0]],
                                  "clues": row[2], "group": group, "samples": row[3]}
                        done[row[0]] = record
                        out.write(json.dumps(record, ensure_ascii=False) + "\n")
                out.flush()
            if i % 100 == 0:
                print(f"  {i:,}/{len(batches):,} batches")

    with open(base + ".csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["group", "category", "old topic", "new topic", "clues", "sample clue", "sample response"])
        for row, _ in todo:
            if row[0] in done:
                r = done[row[0]]
                writer.writerow([r["group"], r["category"], r["old"], r["new"], r["clues"], *r["samples"][0]])

    cost = tokens_in / 1e6 * PRICE_IN + tokens_out / 1e6 * PRICE_OUT
    sorted_now = sum(1 for t in todo if t[0][0] in done)
    print(f"Sorted {sorted_now:,} of {len(todo):,}; {failed} failed batches")
    print(f"Tokens: {tokens_in:,} in, {tokens_out:,} out = about ${cost:.4f}")
    if remaining:
        print(f"At that rate, all {len(rows):,} categories cost about ${cost / len(remaining) * len(rows):.2f}")
    print(f"Review: {os.path.abspath(base)}.csv")


if __name__ == "__main__":
    main()
