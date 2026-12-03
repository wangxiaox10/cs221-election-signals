-- Weekly digest subscribers (#27). Applied with `wrangler d1 migrations apply DB --env production`.
--
-- One row per normalised address (trimmed, lower-cased). email_hash is an HMAC-SHA256 of that
-- address keyed with the SUBSCRIBER_HASH_KEY secret; it carries the unique index, so lookups never
-- scan plain addresses. Confirmation tokens are never stored: only their SHA-256.
-- Timestamps are ISO 8601 UTC strings (e.g. 2026-12-03T10:11:12.345Z), which sort as text.

CREATE TABLE subscribers (
  id                 INTEGER PRIMARY KEY AUTOINCREMENT,
  email_hash         TEXT    NOT NULL,
  email              TEXT    NOT NULL,
  lang               TEXT    NOT NULL DEFAULT 'fr' CHECK (lang IN ('en', 'fr', 'zh-CN')),
  status             TEXT    NOT NULL DEFAULT 'pending'
                             CHECK (status IN ('pending', 'confirmed', 'unsubscribed')),
  created_at         TEXT    NOT NULL,
  confirmed_at       TEXT,
  unsubscribed_at    TEXT,
  confirm_token_hash TEXT,
  confirm_expires_at TEXT,
  confirm_sent_at    TEXT        -- last confirmation e-mail, for the once-an-hour resend limit
);

CREATE UNIQUE INDEX subscribers_email_hash ON subscribers (email_hash);
CREATE UNIQUE INDEX subscribers_confirm_token ON subscribers (confirm_token_hash)
  WHERE confirm_token_hash IS NOT NULL;
CREATE INDEX subscribers_status ON subscribers (status);

-- Fixed-window counters for signup rate limits. key is "ip:<hmac>" or "email:<hmac>"; rows older
-- than a day are deleted on later requests, so no IP-derived value is kept longer than 24 hours.
CREATE TABLE rate_limits (
  key          TEXT    PRIMARY KEY,
  window_start TEXT    NOT NULL,
  count        INTEGER NOT NULL
);
