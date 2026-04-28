"""
database.py — SQLite storage for all hazard types.
"""
import sqlite3
import json
from datetime import datetime

DB_PATH = "disaster_alerts.db"

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS readings (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp       TEXT,
            hazard_type     TEXT DEFAULT 'EARTHQUAKE',
            vibration_count INTEGER,
            frequency       REAL,
            duration        REAL,
            alert_level     TEXT,
            confidence      REAL,
            details         TEXT,
            extra_json      TEXT
        )
    """)
    conn.commit()
    conn.close()
    print("✅ Database initialized")

def save_reading(r: dict):
    # Fields that go into extra_json (hazard-specific)
    standard_keys = {"timestamp","hazard_type","vibration_count","frequency",
                     "duration","alert_level","confidence","details"}
    extra = {k: v for k, v in r.items() if k not in standard_keys}

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        INSERT INTO readings
        (timestamp, hazard_type, vibration_count, frequency, duration,
         alert_level, confidence, details, extra_json)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (
        r.get("timestamp", datetime.now().isoformat()),
        r.get("hazard_type", "EARTHQUAKE"),
        r.get("vibration_count", 0),
        r.get("frequency", 0),
        r.get("duration", 10),
        r.get("alert_level", "green"),
        r.get("confidence", 0),
        r.get("details", ""),
        json.dumps(extra),
    ))
    conn.commit()
    conn.close()

def get_recent_readings(limit=50, hazard=None):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    if hazard:
        c.execute("SELECT * FROM readings WHERE hazard_type=? ORDER BY id DESC LIMIT ?", (hazard, limit))
    else:
        c.execute("SELECT * FROM readings ORDER BY id DESC LIMIT ?", (limit,))
    rows = []
    for row in c.fetchall():
        d = dict(row)
        try:
            d.update(json.loads(d.get("extra_json") or "{}"))
        except:
            pass
        rows.append(d)
    conn.close()
    return rows

def get_alert_history():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM readings WHERE alert_level IN ('orange','red') ORDER BY id DESC LIMIT 50")
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows

def get_stats():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    # Overall totals
    c.execute("SELECT alert_level, COUNT(*) as cnt FROM readings GROUP BY alert_level")
    level_counts = {r["alert_level"]: r["cnt"] for r in c.fetchall()}

    # Per-hazard totals
    c.execute("SELECT hazard_type, COUNT(*) as cnt FROM readings GROUP BY hazard_type")
    hazard_counts = {r["hazard_type"]: r["cnt"] for r in c.fetchall()}

    c.execute("SELECT COUNT(*) as cnt FROM readings")
    total = c.fetchone()["cnt"]

    conn.close()
    return {
        "total":         total,
        "by_level":      level_counts,
        "by_hazard":     hazard_counts,
        "green":         level_counts.get("green", 0),
        "yellow":        level_counts.get("yellow", 0),
        "orange":        level_counts.get("orange", 0),
        "red":           level_counts.get("red", 0),
    }
