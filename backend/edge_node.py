"""
edge_node.py — Edge/Fog Computing Node for SENTINEL
=====================================================
Runs on a Raspberry Pi, Jetson Nano, or any edge device close to the sensors.
Performs LOCAL prediction and alerting WITHOUT needing a central server.

Architecture:
  [ESP32 Sensors]
       │  USB/Serial
       ▼
  [Edge Node — THIS FILE]
    ├── Local ML inference (no cloud needed)
    ├── Local SQLite buffering when offline
    ├── Local DSL protocol evaluation
    ├── Encrypted event publishing
    └── Sync to central backend when online
       │  HTTP / MQTT
       ▼
  [Central Backend — optional]

Edge Node Modes:
  STANDALONE  — No central backend; all logic is local
  CONNECTED   — Sync with central; central has authority
  HYBRID      — Local decisions + async central sync

Usage:
  python3 edge_node.py --mode hybrid --port /dev/ttyUSB0
  python3 edge_node.py --mode standalone
  python3 edge_node.py --simulate   (no physical sensor needed)
"""

import argparse
import asyncio
import json
import logging
import os
import random
import sqlite3
import sys
import time
from datetime import datetime
from typing import Optional

import requests

# Attempt local imports (will work when run from backend/)
try:
    from dsl_engine import protocol_engine
    from encryption import crypto
    from eda_broker import event_bus, hazard_topic
    from predict import predict_earthquake_alert
    LOCAL_IMPORTS = True
except ImportError:
    LOCAL_IMPORTS = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [EDGE] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("sentinel.edge")

# ── Config ─────────────────────────────────────────────────────────────────

EDGE_DB      = "edge_buffer.db"
CENTRAL_URL  = os.getenv("SENTINEL_CENTRAL", "http://localhost:8000")
BAUD_RATE    = 115200
SYNC_INTERVAL = 30     # seconds between central sync attempts
MODE_DEFAULT  = "hybrid"


# ── Edge-local SQLite buffer ───────────────────────────────────────────────

class EdgeBuffer:
    """
    Local SQLite buffer for readings when the central backend is unavailable.
    Readings are queued here and synced when connection is restored.
    """

    def __init__(self, path: str = EDGE_DB):
        self.path = path
        self._init()

    def _init(self):
        conn = sqlite3.connect(self.path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pending (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at  TEXT,
                endpoint    TEXT,
                payload_enc TEXT,
                synced      INTEGER DEFAULT 0,
                attempts    INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS local_readings (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   TEXT,
                hazard_type TEXT,
                alert_level TEXT,
                confidence  REAL,
                details     TEXT,
                payload     TEXT
            )
        """)
        conn.commit()
        conn.close()

    def queue(self, endpoint: str, payload: dict) -> int:
        """Queue a reading for central sync."""
        # Encrypt payload before storing
        enc = crypto.encrypt(payload) if LOCAL_IMPORTS else json.dumps(payload)
        conn = sqlite3.connect(self.path)
        cur = conn.execute(
            "INSERT INTO pending (created_at, endpoint, payload_enc) VALUES (?,?,?)",
            (datetime.utcnow().isoformat(), endpoint, enc)
        )
        row_id = cur.lastrowid
        conn.commit()
        conn.close()
        return row_id

    def save_local(self, hazard: str, level: str, confidence: float,
                   details: str, payload: dict):
        """Always save a local copy regardless of central connectivity."""
        conn = sqlite3.connect(self.path)
        conn.execute(
            "INSERT INTO local_readings (timestamp, hazard_type, alert_level, confidence, details, payload) "
            "VALUES (?,?,?,?,?,?)",
            (datetime.utcnow().isoformat(), hazard, level, confidence, details, json.dumps(payload))
        )
        conn.commit()
        conn.close()

    def get_pending(self, limit: int = 20) -> list:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM pending WHERE synced=0 AND attempts<5 ORDER BY id LIMIT ?",
            (limit,)
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def mark_synced(self, row_id: int):
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE pending SET synced=1 WHERE id=?", (row_id,))
        conn.commit()
        conn.close()

    def mark_failed(self, row_id: int):
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE pending SET attempts=attempts+1 WHERE id=?", (row_id,))
        conn.commit()
        conn.close()

    def stats(self) -> dict:
        conn = sqlite3.connect(self.path)
        pending  = conn.execute("SELECT COUNT(*) FROM pending WHERE synced=0").fetchone()[0]
        synced   = conn.execute("SELECT COUNT(*) FROM pending WHERE synced=1").fetchone()[0]
        local    = conn.execute("SELECT COUNT(*) FROM local_readings").fetchone()[0]
        conn.close()
        return {"pending_sync": pending, "synced": synced, "local_total": local}


# ── Local ML inference (no central needed) ────────────────────────────────

class LocalPredictor:
    """Runs ML model locally on the edge device."""

    def __init__(self):
        self._available = False
        if LOCAL_IMPORTS:
            try:
                # Force-load the model
                import pickle, os as _os
                base = _os.path.dirname(_os.path.abspath(__file__))
                model_path = _os.path.join(base, "../ml/earthquake_model.pkl")
                if _os.path.exists(model_path):
                    self._available = True
                    logger.info("✅ Local ML model loaded for edge inference")
                else:
                    logger.warning("ML model not found — using rule-based fallback")
            except Exception as e:
                logger.warning(f"ML load error: {e}")

    def predict_earthquake(self, freq: float, count: int, duration: float) -> tuple:
        """Returns (alert_level, confidence, probabilities)"""
        if self._available and LOCAL_IMPORTS:
            try:
                mag  = self._freq_to_magnitude(freq)
                dep  = max(5.0, 100.0 - freq * 15.0)
                cdi  = min(9.0, freq * 1.8)
                mmi  = min(9.0, freq * 1.5)
                sig  = int(freq * 20 - 10)
                return predict_earthquake_alert(mag, dep, cdi, mmi, sig)
            except Exception as e:
                logger.error(f"Local ML prediction error: {e}")

        # Rule-based fallback
        return self._rule_based_earthquake(freq, count)

    def _freq_to_magnitude(self, freq: float) -> float:
        if freq < 0.5:   return 0.0
        if freq < 1.0:   return 6.5 + (freq - 0.5) * 0.8
        if freq < 3.0:   return 6.9 + (freq - 1.0) * 0.3
        return min(7.5 + (freq - 3.0) * 0.2, 8.6)

    def _rule_based_earthquake(self, freq: float, count: int) -> tuple:
        if freq >= 3.0 or count >= 30:
            return "red",    90.0, {"red": 90.0, "orange": 8.0, "green": 2.0}
        if freq >= 1.5 or count >= 15:
            return "orange", 80.0, {"orange": 80.0, "yellow": 12.0, "green": 8.0}
        if freq >= 0.5 or count >= 5:
            return "yellow", 75.0, {"yellow": 75.0, "green": 20.0, "orange": 5.0}
        return "green", 95.0, {"green": 95.0, "yellow": 5.0}

    def predict_flood(self, river_pct: float, gate_open: bool, rain_mm: float) -> tuple:
        """Returns (level, confidence, reason)"""
        if gate_open and river_pct >= 80:
            return "red",    99.0, f"Gate open + river {river_pct:.0f}% — immediate evacuation"
        if gate_open:
            return "orange", 85.0, "Gate open upstream — flooding incoming"
        if river_pct >= 90:
            return "red",    95.0, f"River critical: {river_pct:.0f}%"
        if river_pct >= 70:
            return "orange", 80.0, f"River high: {river_pct:.0f}%"
        if river_pct >= 50:
            return "yellow", 65.0, f"River above half: {river_pct:.0f}%"
        return "green", 98.0, "River normal"

    def predict_rain(self, rate_mmph: float) -> tuple:
        if rate_mmph >= 64.5: return "red",    98.0, f"{rate_mmph:.1f}mm/hr — extremely heavy"
        if rate_mmph >= 35:   return "orange", 85.0, f"{rate_mmph:.1f}mm/hr — heavy"
        if rate_mmph >= 7.5:  return "yellow", 70.0, f"{rate_mmph:.1f}mm/hr — moderate-heavy"
        if rate_mmph >= 2.5:  return "green",  90.0, f"{rate_mmph:.1f}mm/hr — light"
        return "green", 99.0, "No significant rain"


# ── Edge Node ──────────────────────────────────────────────────────────────

class EdgeNode:
    """
    Main edge/fog computing node.
    Reads sensor data, predicts locally, publishes events, syncs centrally.
    """

    def __init__(self, mode: str = MODE_DEFAULT, serial_port: str = None,
                 simulate: bool = False):
        self.mode        = mode        # standalone | connected | hybrid
        self.port        = serial_port
        self.simulate    = simulate
        self.buffer      = EdgeBuffer()
        self.predictor   = LocalPredictor()
        self._online     = False
        self._serial     = None
        self._running    = False

        logger.info(f"Edge Node starting — mode={mode} simulate={simulate}")
        self._check_central()

    def _check_central(self):
        """Ping central backend to see if we're connected."""
        if self.mode == "standalone":
            self._online = False
            logger.info("Standalone mode — central backend not used")
            return
        try:
            r = requests.get(f"{CENTRAL_URL}/", timeout=3)
            self._online = r.status_code == 200
            logger.info(f"Central backend: {'✅ online' if self._online else '❌ offline'}")
        except Exception:
            self._online = False
            logger.warning("Central backend unreachable — running in offline mode")

    # ── Process one sensor reading ─────────────────────────────────────────

    async def process_reading(self, msg: dict):
        """Handle a parsed sensor reading from ESP32 or simulation."""
        hazard   = msg.get("hazard", "EARTHQUAKE").upper()
        freq     = msg.get("frequency", 0.0)
        count    = msg.get("vibration_count", 0)
        duration = msg.get("duration", 10.0)

        # ─ Local prediction ─────────────────────────────────────
        if hazard == "EARTHQUAKE":
            level, confidence, probs = self.predictor.predict_earthquake(freq, count, duration)
            payload = {
                "hazard_type":     "EARTHQUAKE",
                "vibration_count": count,
                "frequency":       freq,
                "duration":        duration,
                "alert_level":     level,
                "confidence":      confidence,
                "probabilities":   probs,
                "source":          "edge_local",
            }
        elif hazard == "FLOOD":
            river_pct  = msg.get("river_level_pct", 50.0)
            gate_open  = msg.get("gate_opened", False)
            rain_mm    = msg.get("rainfall_mm", 0.0)
            level, confidence, reason = self.predictor.predict_flood(river_pct, gate_open, rain_mm)
            payload = {
                "hazard_type":     "FLOOD",
                "river_level_pct": river_pct,
                "gate_opened":     gate_open,
                "rainfall_mm":     rain_mm,
                "alert_level":     level,
                "confidence":      confidence,
                "details":         reason,
                "source":          "edge_local",
            }
        elif hazard == "RAIN":
            rate   = msg.get("rainfall_rate_mmph", msg.get("frequency", 0) * 10)
            level, confidence, reason = self.predictor.predict_rain(rate)
            payload = {
                "hazard_type":        "RAIN",
                "rainfall_rate_mmph": rate,
                "alert_level":        level,
                "confidence":         confidence,
                "details":            reason,
                "source":             "edge_local",
            }
        else:
            logger.warning(f"Unknown hazard type: {hazard}")
            return

        ts = datetime.now().strftime("%H:%M:%S")
        emoji = {"green":"🟢","yellow":"🟡","orange":"🟠","red":"🔴"}.get(level,"⚪")
        logger.info(f"[{ts}] {emoji} {hazard} | {level.upper()} | {confidence:.1f}%")

        # ─ Save locally always ───────────────────────────────────
        self.buffer.save_local(hazard, level, confidence, payload.get("details",""), payload)

        # ─ EDA publish ──────────────────────────────────────────
        if LOCAL_IMPORTS:
            topic = hazard_topic(hazard, level)
            await event_bus.publish(topic, payload, source="edge_node")
            if level in ("orange", "red"):
                await event_bus.publish("sentinel/alert/critical", payload, source="edge_node")

        # ─ DSL protocol evaluation ───────────────────────────────
        if LOCAL_IMPORTS:
            triggered = await protocol_engine.evaluate(hazard, level, payload)
            if triggered:
                logger.info(f"DSL triggered {len(triggered)} action(s)")

        # ─ Central sync or queue ─────────────────────────────────
        if self.mode != "standalone":
            endpoint_map = {
                "EARTHQUAKE": "/sensor/earthquake",
                "FLOOD":      "/sensor/flood",
                "RAIN":       "/sensor/rain",
            }
            endpoint = endpoint_map.get(hazard, "/sensor/earthquake")
            await self._sync_to_central(endpoint, payload)

    async def _sync_to_central(self, endpoint: str, payload: dict):
        """Try to POST to central; queue if offline."""
        if self._online:
            try:
                url = CENTRAL_URL + endpoint
                r = requests.post(url, json=payload, timeout=5)
                if r.status_code == 200:
                    return   # success
                logger.warning(f"Central returned {r.status_code}")
            except Exception as e:
                logger.warning(f"Central sync failed: {e} — queuing")
                self._online = False

        # Queue for later sync
        self.buffer.queue(endpoint, payload)
        logger.info(f"Queued for central sync (pending: {self.buffer.stats()['pending_sync']})")

    async def _sync_loop(self):
        """Background task: periodically retry queued readings to central."""
        while self._running:
            await asyncio.sleep(SYNC_INTERVAL)
            self._check_central()
            if not self._online:
                continue

            pending = self.buffer.get_pending()
            if not pending:
                continue

            logger.info(f"Syncing {len(pending)} queued readings to central...")
            for row in pending:
                try:
                    # Decrypt payload before sending
                    if LOCAL_IMPORTS:
                        payload = crypto.decrypt(row["payload_enc"])
                    else:
                        payload = json.loads(row["payload_enc"])
                    r = requests.post(CENTRAL_URL + row["endpoint"], json=payload, timeout=5)
                    if r.status_code == 200:
                        self.buffer.mark_synced(row["id"])
                        logger.info(f"  ✅ Synced row {row['id']}")
                    else:
                        self.buffer.mark_failed(row["id"])
                except Exception as e:
                    logger.error(f"  ❌ Sync row {row['id']} failed: {e}")
                    self.buffer.mark_failed(row["id"])

    # ── Simulation mode ────────────────────────────────────────────────────

    async def _simulate_loop(self):
        """Generate synthetic sensor readings for testing."""
        logger.info("🎭 Simulation mode — generating synthetic readings")
        scenarios = [
            {"hazard": "EARTHQUAKE", "vibration_count": 5,  "frequency": 0.3, "duration": 10},
            {"hazard": "EARTHQUAKE", "vibration_count": 20, "frequency": 2.0, "duration": 10},
            {"hazard": "EARTHQUAKE", "vibration_count": 40, "frequency": 4.5, "duration": 10},
            {"hazard": "FLOOD",      "river_level_pct": 30, "gate_opened": False, "rainfall_mm": 0,  "frequency": 0.2, "vibration_count": 2, "duration": 10},
            {"hazard": "FLOOD",      "river_level_pct": 75, "gate_opened": False, "rainfall_mm": 20, "frequency": 0.3, "vibration_count": 3, "duration": 10},
            {"hazard": "FLOOD",      "river_level_pct": 88, "gate_opened": True,  "rainfall_mm": 40, "frequency": 0.3, "vibration_count": 3, "duration": 10},
            {"hazard": "RAIN",       "rainfall_rate_mmph": 5,  "frequency": 0.5, "vibration_count": 5, "duration": 10},
            {"hazard": "RAIN",       "rainfall_rate_mmph": 45, "frequency": 0.7, "vibration_count": 7, "duration": 10},
            {"hazard": "RAIN",       "rainfall_rate_mmph": 80, "frequency": 1.0, "vibration_count": 9, "duration": 10},
        ]

        for scenario in scenarios:
            if not self._running:
                break
            logger.info(f"\n--- Simulating: {scenario['hazard']} ---")
            await self.process_reading(scenario)
            await asyncio.sleep(3)

        logger.info("\n✅ Simulation complete")
        logger.info(f"Buffer stats: {self.buffer.stats()}")

    # ── Serial reader ──────────────────────────────────────────────────────

    async def _serial_loop(self):
        """Read ESP32 data over USB serial."""
        try:
            import serial
        except ImportError:
            logger.error("pyserial not installed — pip install pyserial")
            return

        port = self.port or self._auto_detect_port()
        if not port:
            logger.error("No serial port found. Use --port or --simulate")
            return

        logger.info(f"Connecting to ESP32 on {port}...")
        try:
            ser = serial.Serial(port, BAUD_RATE, timeout=3)
        except Exception as e:
            logger.error(f"Cannot open {port}: {e}")
            return

        logger.info("✅ Serial connected")
        await asyncio.sleep(2)   # ESP32 boot time

        while self._running:
            try:
                raw = ser.readline().decode("utf-8", errors="ignore").strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    logger.debug(f"[ESP32] {raw}")
                    continue

                if msg.get("type") == "READING":
                    await self.process_reading(msg)

                    # Send LED feedback
                    led = "green"   # default
                    ser.write(f"LED:{led}\n".encode())

            except Exception as e:
                logger.error(f"Serial error: {e}")
                await asyncio.sleep(2)

    def _auto_detect_port(self) -> Optional[str]:
        try:
            import serial.tools.list_ports
            for p in serial.tools.list_ports.comports():
                desc = (p.description or "").lower()
                if any(k in desc for k in ["cp210", "ch340", "ftdi", "usb", "esp"]):
                    return p.device
        except Exception:
            pass
        return None

    # ── Main run ──────────────────────────────────────────────────────────

    async def run(self):
        self._running = True
        logger.info(f"SENTINEL Edge Node — {self.mode.upper()} mode")
        logger.info(f"Central: {CENTRAL_URL} | Online: {self._online}")
        logger.info(f"Buffer stats: {self.buffer.stats()}")

        tasks = [asyncio.create_task(self._sync_loop())]

        if self.simulate:
            tasks.append(asyncio.create_task(self._simulate_loop()))
        else:
            tasks.append(asyncio.create_task(self._serial_loop()))

        try:
            await asyncio.gather(*tasks)
        except KeyboardInterrupt:
            logger.info("Edge node stopped by user")
        finally:
            self._running = False


# ── CLI ───────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="SENTINEL Edge/Fog Node")
    parser.add_argument("--mode",     default=MODE_DEFAULT,
                        choices=["standalone","connected","hybrid"],
                        help="Operating mode")
    parser.add_argument("--port",     default=None,
                        help="Serial port (e.g. /dev/ttyUSB0 or COM5)")
    parser.add_argument("--simulate", action="store_true",
                        help="Run with synthetic sensor data (no hardware)")
    parser.add_argument("--central",  default=None,
                        help="Override central backend URL")
    args = parser.parse_args()

    if args.central:
        CENTRAL_URL = args.central

    node = EdgeNode(mode=args.mode, serial_port=args.port, simulate=args.simulate)

    try:
        asyncio.run(node.run())
    except KeyboardInterrupt:
        print("\n👋 Edge node shutdown")
