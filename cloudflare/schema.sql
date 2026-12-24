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

-- Exact UTF-8 files from the publisher. Keep only the most recent verified pair.
CREATE TABLE IF NOT EXISTS market_snapshot (
  id INTEGER PRIMARY KEY CHECK(id=1), trade_date TEXT NOT NULL, checked_at TEXT NOT NULL,
  digest TEXT NOT NULL, market_index TEXT NOT NULL, price TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS auction_date_order ON auction_dates(
  trade_date DESC, board DESC, CAST(post AS INTEGER) DESC
);
