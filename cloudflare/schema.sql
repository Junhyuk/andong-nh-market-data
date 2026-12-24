CREATE TABLE IF NOT EXISTS auction_dates (
  board TEXT NOT NULL, post TEXT NOT NULL, trade_date TEXT NOT NULL,
  title TEXT NOT NULL, checked_at TEXT NOT NULL,
  PRIMARY KEY (board, post)
);
CREATE INDEX IF NOT EXISTS by_day ON auction_dates(trade_date DESC, board, post);
CREATE TABLE IF NOT EXISTS completed (
  day TEXT PRIMARY KEY, board TEXT NOT NULL, post TEXT NOT NULL, digest TEXT NOT NULL,
  checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatch_slots (
  slot TEXT PRIMARY KEY, status TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
