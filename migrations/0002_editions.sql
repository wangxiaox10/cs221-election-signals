-- Weekly digest editions and per-recipient sends (#30).
--
-- An edition is uploaded once by the workflow (POST /api/admin/editions); a second upload of the
-- same edition_id changes nothing. The Cron-driven sender claims (edition_id, subscriber_id) in
-- `sends` before each e-mail, so a retry or an overlapping run never sends a second copy.

CREATE TABLE editions (
  edition_id   TEXT PRIMARY KEY,             -- data snapshot date, YYYY-MM-DD (digest.py)
  content      TEXT NOT NULL,                -- JSON {subjects, html, text}, one entry per language
  status       TEXT NOT NULL DEFAULT 'queued'
               CHECK (status IN ('queued', 'sending', 'done', 'cancelled')),
  created_at   TEXT NOT NULL,                -- subscribers confirmed after this don't get the edition
  finished_at  TEXT,
  note         TEXT                          -- why it was cancelled, for the maintainer
);

CREATE TABLE sends (
  edition_id      TEXT    NOT NULL REFERENCES editions (edition_id) ON DELETE CASCADE,
  subscriber_id   INTEGER NOT NULL,
  status          TEXT    NOT NULL CHECK (status IN ('sending', 'sent', 'retry', 'failed')),
  attempts        INTEGER NOT NULL DEFAULT 1,
  claimed_at      TEXT    NOT NULL,
  next_attempt_at TEXT,                      -- for 'retry'
  sent_at         TEXT,
  error           TEXT,                      -- provider status code or error name; never an address
  PRIMARY KEY (edition_id, subscriber_id)
);

CREATE INDEX sends_status ON sends (edition_id, status);
