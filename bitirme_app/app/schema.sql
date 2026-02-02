CREATE TABLE IF NOT EXISTS detections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  animal TEXT NOT NULL,
  confidence REAL NOT NULL,
  image_path TEXT,
  source TEXT DEFAULT 'picam2'
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

INSERT OR IGNORE INTO settings(key, value) VALUES ('alarm_enabled', '0');
