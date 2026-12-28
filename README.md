# ClueStorer

ClueStorer is a Java-based application designed to scrape Jeopardy! game data from public web archives and store the clues, categories, and metadata into a local database. It also includes a bulk loader for pre-existing TSV datasets.

## Features

*   **Game Scraping**: Connects to game URLs to extract categories, clues, and correct responses.
*   **Round Handling**: Intelligently parses clues from the Jeopardy!, Double Jeopardy!, and Final Jeopardy! rounds.
*   **Special Clue Detection**: Identifies "Daily Double" clues and calculates their nominal board value (e.g., $800) rather than the wagered amount.
*   **Season Traversal**: Includes functionality to scrape season pages and aggregate game links.
*   **TSV Bulk Loader**: Loads pre-existing clue datasets in TSV format into the same database.
*   **Data Model**: Captures granular details including:
    *   Game ID and Date
    *   Category names
    *   Clue values and text
    *   Correct responses

## Tech Stack

*   **Java 21**: Core application logic.
*   **Jsoup**: Used for connecting to web pages and parsing HTML DOM elements.
*   **HikariCP**: Connection pooling for efficient database access.
*   **Apache Commons CSV**: TSV file parsing for the bulk loader.
*   **SLF4J + Logback**: Logging.
*   **PostgreSQL**: Local database used for persistence via JDBC.

## Database Setup

The application requires a PostgreSQL database running locally. All DDL is tracked in [`db/migrations.sql`](db/migrations.sql) — run that file against your database to set up the full schema:

```bash
psql -U your_user -d your_db -f db/migrations.sql
```

Set the following environment variables before running either entry point:

```bash
export DB_URL=jdbc:postgresql://localhost:5432/your_db
export DB_USER=your_user
export DB_PASSWORD=your_password
```

## Usage

### Scraper — `ClueStorage`

Scrapes a full season from J! Archive and stores clues. Accepts a Season ID as a command-line argument.

```bash
# Scrape Season 42
mvn compile exec:java -Dexec.mainClass=org.storer.ClueStorage -Dexec.args="42"
```

Scraped clues get random IDs, with no check for clues that are already stored, so don't scrape games that the TSV dataset covers (or will cover later).

### TSV Bulk Loader — `TsvLoader`

Loads a pre-existing TSV dataset into the database. The seasons 1–42 dataset used by this project is sourced from [jwolle1/jeopardy_clue_dataset v42](https://github.com/jwolle1/jeopardy_clue_dataset/releases/tag/v42). Expects the standard column layout: `round, clue_value, daily_double_value, category, comments, answer, question, air_date, notes`.

```bash
# Load the seasons 1-42 combined dataset (add --dry-run before the path to only count rows)
mvn compile exec:java -Dexec.mainClass=org.storer.loader.TsvLoader \
  -Dexec.args="jeopardy_dataset_seasons_1-42/combined_season1-42.tsv"

# Then turn the dataset's escaped quotes (\") into plain ones
psql -d jeopardy -f db/clean_quotes.sql
```

The loader is **idempotent** — re-running it on the same file will not create duplicate rows. A clue's ID is a hash of its round, category, response and date as written in the file, so always load first and clean the quotes afterwards. If a newer dataset corrects one of those fields, the clue is added again under a new ID and the old version has to be deleted (v42 had 8 of these).

> **Note on `game_id`:** The scraper uses J! Archive's internal game IDs (e.g., `9036`). The TSV loader has no equivalent, so it derives `game_id` from the air date as a plain integer (e.g., `1984-09-10` → `19840910`). These two ID spaces do not overlap, but they are not linked to each other.

> **Note on `category_number`:** The TSV dataset does not include column/category position data. Rows loaded by `TsvLoader` will have `category_number = -1`.

## Study topics (`pipeline/`)

Each Jeopardy category belongs to one of the 43 study topics in `pipeline/topics.json`, stored in `category_mappings`. Claude Haiku does the sorting, using the category name and up to 5 sample clues.

Setup (Python 3.10+):

```bash
uv venv --seed --python 3.13 .venv     # or: python3 -m venv .venv
.venv/bin/pip install -r pipeline/requirements.txt
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

After loading new clues:

```bash
.venv/bin/python pipeline/classify_topics.py --new                        # sorts categories without a topic
# check build/topics/new.csv, then:
.venv/bin/python pipeline/apply_topics.py build/topics/new.jsonl          # dry run
.venv/bin/python pipeline/apply_topics.py build/topics/new.jsonl --apply  # save
```

`classify_topics.py` never writes to the database. `apply_topics.py` saves everything in one transaction, refuses to leave a clue without a topic, keeps the old rows in `*_before_<time>` tables and prints the statements that undo it. Both connect with `--dsn` (default `dbname=jeopardy`), not the `DB_*` variables.

To rename or merge topics, edit `topics.json` and pass `--rename "Old=New"` so past results move too.

`normalize_categories.py` and `consolidate_topics.py` are the original sorting scripts. **Don't run them:** they use old topic lists and would overwrite the current topics. `cluster_clues.py` is an unused experiment.

## Disclaimer

This project is for educational purposes and personal data archiving. Please ensure you comply with the Terms of Service of any website you scrape.
