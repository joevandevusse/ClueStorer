-- Turns the dataset's escaped quotes (\" and \') into plain quotes, in both
-- clues_java and category_mappings. The two tables are joined on the category
-- name, so they must always be cleaned together.
--
-- Run it after every TsvLoader load, never before: clue IDs are hashes of the
-- raw text, and the loader uses them to skip clues it has already stored.
-- Safe to run again; a second run changes nothing.
--
--   psql -d jeopardy -f db/clean_quotes.sql

\set ON_ERROR_STOP on

BEGIN;

UPDATE clues_java
SET category = REPLACE(REPLACE(category, '\"', '"'), '\''', ''''),
    question = REPLACE(REPLACE(question, '\"', '"'), '\''', ''''),
    answer   = REPLACE(REPLACE(answer,   '\"', '"'), '\''', '''')
WHERE POSITION('\"' IN category) > 0 OR POSITION('\''' IN category) > 0
   OR POSITION('\"' IN question) > 0 OR POSITION('\''' IN question) > 0
   OR POSITION('\"' IN answer)   > 0 OR POSITION('\''' IN answer)   > 0;

-- If the clean spelling is already mapped, keep that mapping and drop the escaped one.
DELETE FROM category_mappings m
USING category_mappings clean
WHERE m.jeopardy_category <> clean.jeopardy_category
  AND clean.jeopardy_category =
      REPLACE(REPLACE(m.jeopardy_category, '\"', '"'), '\''', '''');

UPDATE category_mappings
SET jeopardy_category = REPLACE(REPLACE(jeopardy_category, '\"', '"'), '\''', '''')
WHERE POSITION('\"' IN jeopardy_category) > 0 OR POSITION('\''' IN jeopardy_category) > 0;

COMMIT;

SELECT COUNT(*) AS clues_without_topic, COUNT(DISTINCT category) AS categories_without_topic
FROM clues_java c
WHERE NOT EXISTS (SELECT 1 FROM category_mappings m WHERE m.jeopardy_category = c.category);
