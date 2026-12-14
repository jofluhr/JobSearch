-- jobs.ch alert mails are a new Source. postings.source has a CHECK constraint, which SQLite can only
-- change by rebuilding the table. executescript runs outside a transaction, so foreign keys can be
-- switched off around the rebuild; posting_terms keeps pointing at postings by name.
PRAGMA foreign_keys = OFF;
BEGIN;

CREATE TABLE postings_new (
    id           INTEGER PRIMARY KEY,
    job_id       INTEGER REFERENCES jobs(id),
    source       TEXT NOT NULL CHECK (source IN ('bundesagentur', 'indeed', 'career_page', 'jobs_ch')),
    source_id    TEXT NOT NULL,
    url          TEXT,
    title        TEXT NOT NULL,
    company      TEXT NOT NULL,
    location_raw TEXT,
    description  TEXT,
    is_snippet   INTEGER NOT NULL DEFAULT 0,
    raw_json     TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    UNIQUE (source, source_id)
);
INSERT INTO postings_new (id, job_id, source, source_id, url, title, company, location_raw, description,
                          is_snippet, raw_json, first_seen, last_seen)
SELECT id, job_id, source, source_id, url, title, company, location_raw, description,
       is_snippet, raw_json, first_seen, last_seen FROM postings;
DROP TABLE postings;
ALTER TABLE postings_new RENAME TO postings;
CREATE INDEX postings_job ON postings(job_id);

COMMIT;
PRAGMA foreign_keys = ON;
