"""
main.py — Multi-Hazard Disaster Alert System Backend
Handles: Earthquake, Flood, Heavy Rain alerts
SMS sent per AREA (Area A, B, C each have their own contact list)
"""
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from datetime import datetime
from typing import Optional
import uvicorn
import os

from predict import predict_earthquake_alert
from database import init_db, save_reading, get_recent_readings, get_alert_history, get_stats
from alert import send_area_alerts

# ── New modules: EDA, DSL, Encryption ─────────────────────────────────────
from eda_broker import event_bus, hazard_topic, critical_topic
from dsl_engine import protocol_engine
from encryption import crypto
from weather_forecast import weather_service, build_rain_sms_forecast

app = FastAPI(title="Multi-Hazard Disaster Alert System", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

init_db()

# ── Area-based phone number registry ──────────────────────────
# Each area has its own contacts. Alerts are area-specific.
AREA_CONTACTS = {
    "A": {
        "name":     "Area A — Riverside Zone",
        "numbers":  ["+91XXXXXXXXXX", "+91XXXXXXXXXX"],  # fill real numbers
        "hazards":  ["EARTHQUAKE", "FLOOD", "RAIN"],     # which hazards affect this area
    },
    "B": {
        "name":     "Area B — Hillside Zone",
        "numbers":  ["+91XXXXXXXXXX", "+91XXXXXXXXXX"],
        "hazards":  ["EARTHQUAKE", "RAIN"],
    },
    "C": {
        "name":     "Area C — Valley Zone",
        "numbers":  ["+91XXXXXXXXXX"],
        "hazards":  ["EARTHQUAKE", "FLOOD", "RAIN"],
    },
}

# ── Pydantic models ───────────────────────────────────────────
class SensorData(BaseModel):
    vibration_count: int
    duration: float
    frequency: float
    hazard_type: str = "EARTHQUAKE"

class ManualInput(BaseModel):
    magnitude: float
    depth: float
    cdi: float
    mmi: float
    sig: float

class FloodSensorData(BaseModel):
    river_level_pct: float        # 0-100% (how full the river is)
    gate_opened: bool = False
    rainfall_mm: float = 0.0
    duration: float = 10.0
    vibration_count: int = 0
    frequency: float = 0.0

class RainSensorData(BaseModel):
    rainfall_rate_mmph: float     # mm per hour
    duration: float = 10.0
    vibration_count: int = 0
    frequency: float = 0.0

# ── Feature estimation from vibration → earthquake ML ─────────
def estimate_earthquake_features(freq: float, count: int, duration: float):
    if freq < 0.5:   magnitude = 0.0
    elif freq < 1.0: magnitude = 6.5 + (freq - 0.5) * 0.8
    elif freq < 3.0: magnitude = 6.9 + (freq - 1.0) * 0.3
    else:            magnitude = min(7.5 + (freq - 3.0) * 0.2, 8.6)

    depth = max(5.0, 100.0 - (freq * 15.0))
    cdi   = min(9.0, freq * 1.8)
    mmi   = min(9.0, freq * 1.5)
    sig   = int((freq * 20) - 10)
    return round(magnitude, 2), round(depth, 2), round(cdi, 2), round(mmi, 2), sig

# ── Flood alert level logic ────────────────────────────────────
def classify_flood(river_level_pct: float, gate_opened: bool, rainfall_mm: float):
    """
    river_level_pct: how full the river is (0-100%).
    gate_opened: dam/sluice gate opened upstream (True = flooding incoming).
    rainfall_mm: recent rainfall accumulation.
    """
    if gate_opened and river_level_pct >= 80:
        return "red",    99.0, "IMMEDIATE FLOOD — Gate opened, river at critical level"
    if gate_opened:
        return "orange", 85.0, "FLOOD WARNING — Gate opened upstream"
    if river_level_pct >= 90:
        return "red",    95.0, "CRITICAL FLOOD RISK — River nearly full"
    if river_level_pct >= 70:
        return "orange", 80.0, "FLOOD WATCH — River level high"
    if river_level_pct >= 50:
        return "yellow", 65.0, "ELEVATED — River above half capacity"
    return "green", 95.0, "Normal river level"

# ── Rain alert level logic ─────────────────────────────────────
def classify_rain(rainfall_rate_mmph: float):
    """
    IMD (India Meteorological Department) classification:
    0–2.5   : Light rain
    2.5–7.5 : Moderate
    7.5–35  : Rather Heavy
    35–64.5 : Heavy
    64.5+   : Very Heavy / Extremely Heavy
    """
    if rainfall_rate_mmph >= 64.5:
        return "red",    98.0, "EXTREMELY HEAVY RAIN — Flash flood risk"
    if rainfall_rate_mmph >= 35:
        return "orange", 85.0, "HEAVY RAIN — Seek shelter, avoid low areas"
    if rainfall_rate_mmph >= 7.5:
        return "yellow", 70.0, "MODERATE-HEAVY RAIN — Stay alert"
    if rainfall_rate_mmph >= 2.5:
        return "green",  90.0, "Light to moderate rain"
    return "green", 99.0, "No significant rain"

# ── Build SMS messages per hazard ─────────────────────────────
def build_earthquake_sms(freq, mag, alert_level, confidence, area_name):
    level_emoji = {"green":"🟢","yellow":"🟡","orange":"🟠","red":"🔴"}.get(alert_level,"⚪")
    return (
        f"{level_emoji} EARTHQUAKE ALERT [{alert_level.upper()}]\n"
        f"Area: {area_name}\n"
        f"Magnitude: {mag} | Freq: {freq:.2f}Hz\n"
        f"Confidence: {confidence:.0f}%\n"
        f"Time: {datetime.now().strftime('%d-%b %H:%M')}\n"
        f"⚠️ Follow evacuation protocol!"
    )

def build_flood_sms(river_pct, gate_opened, alert_level, reason, area_name):
    level_emoji = {"green":"🟢","yellow":"🟡","orange":"🟠","red":"🔴"}.get(alert_level,"⚪")
    gate_str = "YES — Gate OPENED" if gate_opened else "No"
    return (
        f"{level_emoji} FLOOD ALERT [{alert_level.upper()}]\n"
        f"Area: {area_name}\n"
        f"River Level: {river_pct:.0f}% capacity\n"
        f"Gate Opened: {gate_str}\n"
        f"Status: {reason}\n"
        f"Time: {datetime.now().strftime('%d-%b %H:%M')}\n"
        f"⚠️ Move to higher ground immediately!"
    )

def build_rain_sms(rate_mmph, alert_level, reason, area_name):
    level_emoji = {"green":"🟢","yellow":"🟡","orange":"🟠","red":"🔴"}.get(alert_level,"⚪")
    return (
        f"{level_emoji} HEAVY RAIN ALERT [{alert_level.upper()}]\n"
        f"Area: {area_name}\n"
        f"Rainfall Rate: {rate_mmph:.1f} mm/hr\n"
        f"Status: {reason}\n"
        f"Time: {datetime.now().strftime('%d-%b %H:%M')}\n"
        f"⚠️ Avoid outdoors & low-lying roads!"
    )

# ── Earthquake endpoint ───────────────────────────────────────
@app.post("/sensor/earthquake")
async def receive_earthquake(data: SensorData):
    try:
        mag, dep, cdi, mmi, sig = estimate_earthquake_features(
            data.frequency, data.vibration_count, data.duration
        )
        alert_level, confidence, probabilities = predict_earthquake_alert(mag, dep, cdi, mmi, sig)

        reading = {
            "timestamp":       datetime.now().isoformat(),
            "hazard_type":     "EARTHQUAKE",
            "vibration_count": data.vibration_count,
            "frequency":       data.frequency,
            "duration":        data.duration,
            "magnitude":       mag,
            "depth":           dep,
            "alert_level":     alert_level,
            "confidence":      confidence,
            "details":         f"mag={mag}, depth={dep}km",
        }
        save_reading(reading)

        sms_results = {}
        if alert_level in ["orange", "red"]:
            for area_id, area_info in AREA_CONTACTS.items():
                if "EARTHQUAKE" in area_info["hazards"]:
                    msg = build_earthquake_sms(data.frequency, mag, alert_level, confidence, area_info["name"])
                    sent = send_area_alerts(msg, area_info["numbers"])
                    sms_results[area_id] = sent

        # ── EDA: publish event ──────────────────────────────────────────
        event_payload = {**reading, "probabilities": probabilities}
        await event_bus.publish(hazard_topic("EARTHQUAKE", alert_level), event_payload, source="api")
        if alert_level in ("orange", "red"):
            await event_bus.publish(critical_topic(), event_payload, source="api")

        # ── DSL: evaluate emergency protocols ───────────────────────────
        dsl_actions = await protocol_engine.evaluate("EARTHQUAKE", alert_level, event_payload)

        return {
            "status":          "ok",
            "hazard_type":     "EARTHQUAKE",
            "alert_level":     alert_level,
            "confidence":      confidence,
            "probabilities":   probabilities,
            "magnitude":       mag,
            "depth":           dep,
            "sms_sent":        any(sms_results.values()),
            "sms_areas":       sms_results,
            "dsl_actions":     dsl_actions,
            "timestamp":       datetime.now().isoformat(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── Flood endpoint ────────────────────────────────────────────
@app.post("/sensor/flood")
async def receive_flood(data: FloodSensorData):
    try:
        alert_level, confidence, reason = classify_flood(
            data.river_level_pct, data.gate_opened, data.rainfall_mm
        )

        reading = {
            "timestamp":       datetime.now().isoformat(),
            "hazard_type":     "FLOOD",
            "vibration_count": data.vibration_count,
            "frequency":       data.frequency,
            "duration":        data.duration,
            "river_level_pct": data.river_level_pct,
            "gate_opened":     data.gate_opened,
            "rainfall_mm":     data.rainfall_mm,
            "alert_level":     alert_level,
            "confidence":      confidence,
            "details":         reason,
        }
        save_reading(reading)

        sms_results = {}
        if alert_level in ["orange", "red"]:
            for area_id, area_info in AREA_CONTACTS.items():
                if "FLOOD" in area_info["hazards"]:
                    msg = build_flood_sms(data.river_level_pct, data.gate_opened, alert_level, reason, area_info["name"])
                    sent = send_area_alerts(msg, area_info["numbers"])
                    sms_results[area_id] = sent

        # ── EDA + DSL ───────────────────────────────────────────────────
        await event_bus.publish(hazard_topic("FLOOD", alert_level), reading, source="api")
        if alert_level in ("orange", "red"):
            await event_bus.publish(critical_topic(), reading, source="api")
        dsl_actions = await protocol_engine.evaluate("FLOOD", alert_level, reading)

        return {
            "status":          "ok",
            "hazard_type":     "FLOOD",
            "alert_level":     alert_level,
            "confidence":      confidence,
            "river_level_pct": data.river_level_pct,
            "gate_opened":     data.gate_opened,
            "reason":          reason,
            "sms_sent":        any(sms_results.values()),
            "sms_areas":       sms_results,
            "dsl_actions":     dsl_actions,
            "timestamp":       datetime.now().isoformat(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── Rain endpoint ─────────────────────────────────────────────
@app.post("/sensor/rain")
async def receive_rain(data: RainSensorData):
    try:
        alert_level, confidence, reason = classify_rain(data.rainfall_rate_mmph)

        reading = {
            "timestamp":          datetime.now().isoformat(),
            "hazard_type":        "RAIN",
            "vibration_count":    data.vibration_count,
            "frequency":          data.frequency,
            "duration":           data.duration,
            "rainfall_rate_mmph": data.rainfall_rate_mmph,
            "alert_level":        alert_level,
            "confidence":         confidence,
            "details":            reason,
        }
        save_reading(reading)

        sms_results = {}
        if alert_level in ["orange", "red"]:
            for area_id, area_info in AREA_CONTACTS.items():
                if "RAIN" in area_info["hazards"]:
                    msg = build_rain_sms(data.rainfall_rate_mmph, alert_level, reason, area_info["name"])
                    sent = send_area_alerts(msg, area_info["numbers"])
                    sms_results[area_id] = sent

        # ── EDA + DSL ───────────────────────────────────────────────────
        await event_bus.publish(hazard_topic("RAIN", alert_level), reading, source="api")
        if alert_level in ("orange", "red"):
            await event_bus.publish(critical_topic(), reading, source="api")
        dsl_actions = await protocol_engine.evaluate("RAIN", alert_level, reading)

        return {
            "status":             "ok",
            "hazard_type":        "RAIN",
            "alert_level":        alert_level,
            "confidence":         confidence,
            "rainfall_rate_mmph": data.rainfall_rate_mmph,
            "reason":             reason,
            "sms_sent":           any(sms_results.values()),
            "sms_areas":          sms_results,
            "dsl_actions":        dsl_actions,
            "timestamp":          datetime.now().isoformat(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── Legacy / manual endpoints ─────────────────────────────────
@app.post("/sensor")
async def legacy_sensor(data: SensorData):
    """Legacy endpoint — routes to earthquake."""
    return await receive_earthquake(data)

@app.post("/predict")
async def manual_predict(data: ManualInput):
    alert_level, confidence, probabilities = predict_earthquake_alert(
        data.magnitude, data.depth, data.cdi, data.mmi, data.sig
    )
    return {"alert_level": alert_level, "confidence": confidence, "probabilities": probabilities}

@app.get("/readings")
def get_readings(limit: int = 50, hazard: str = None):
    return {"readings": get_recent_readings(limit, hazard)}

@app.get("/alerts")
def get_alerts():
    return {"alerts": get_alert_history()}

@app.get("/stats")
def get_system_stats():
    return get_stats()

@app.get("/areas")
def get_areas():
    return {"areas": {k: {"name": v["name"], "hazards": v["hazards"]} for k, v in AREA_CONTACTS.items()}}

# ── EDA endpoints ─────────────────────────────────────────────────────────
@app.get("/events")
def get_events(topic: str = "sentinel/#", limit: int = 50):
    """Return recent events from the EDA bus."""
    return {"events": event_bus.get_history(topic_filter=topic, limit=limit)}

@app.get("/events/stats")
def get_event_stats():
    return event_bus.get_stats()

# ── DSL / Protocol endpoints ──────────────────────────────────────────────
@app.get("/protocols")
def list_protocols():
    """List all loaded emergency response protocols."""
    return {"protocols": protocol_engine.list_protocols()}

@app.post("/protocols/reload")
def reload_protocols():
    """Hot-reload protocols.yaml without restarting."""
    protocol_engine.reload()
    return {"status": "ok", "count": len(protocol_engine.protocols)}

@app.post("/protocols/test")
async def test_protocol(hazard: str = "FLOOD", level: str = "red",
                        river_level_pct: float = 85, gate_opened: bool = True,
                        rainfall_rate_mmph: float = 70, magnitude: float = 7.2):
    """Dry-run protocol evaluation against a synthetic payload."""
    payload = {
        "hazard_type":        hazard.upper(),
        "alert_level":        level,
        "river_level_pct":    river_level_pct,
        "gate_opened":        gate_opened,
        "rainfall_rate_mmph": rainfall_rate_mmph,
        "rainfall_mm":        rainfall_rate_mmph * 0.5,
        "magnitude":          magnitude,
        "confidence":         90.0,
    }
    actions = await protocol_engine.evaluate(hazard.upper(), level, payload)
    return {"matched_actions": actions, "payload_used": payload}

# ── Crypto / Security endpoints ───────────────────────────────────────────
@app.get("/crypto/status")
def crypto_status():
    """Return encryption system status."""
    return crypto.status()

@app.post("/crypto/rotate")
def rotate_keys():
    """Force-rotate the master encryption key."""
    crypto.rotate_master_key()
    return {"status": "ok", "message": "Master key rotated"}

@app.get("/crypto/area-key/{area_id}")
def generate_area_key(area_id: str, ttl_hours: int = 24):
    """Generate a new per-area encryption key."""
    key = crypto.generate_area_key(area_id, ttl_hours)
    return {"area_id": area_id, "key_b64": key[:16] + "...", "ttl_hours": ttl_hours}

# ── Edge node status ──────────────────────────────────────────────────────
@app.get("/edge/status")
def edge_status():
    """Report edge node connectivity (for connected/hybrid modes)."""
    return {
        "message": "Edge node runs separately via edge_node.py",
        "modes":   ["standalone", "connected", "hybrid"],
        "command": "python3 edge_node.py --mode hybrid --simulate",
    }

@app.get("/")
def root():
    return {"message": "Multi-Hazard Disaster Alert System v2.0", "status": "running",
            "hazards": ["EARTHQUAKE", "FLOOD", "RAIN"]}

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)

# ── Weather / Flood Forecast endpoints ────────────────────────────────────

@app.get("/weather/forecast")
def get_weather_forecast(
    current_fill_pct: float = 40.0,
    force_refresh: bool = False,
):
    """
    7-day rainfall forecast → river fill model → pre-emptive flood warnings.
    Uses Open-Meteo (free, no API key). Falls back to synthetic data offline.
    """
    try:
        result = weather_service.analyze(
            current_fill_pct=current_fill_pct,
            force_refresh=force_refresh,
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/weather/notify")
async def send_forecast_notifications(
    current_fill_pct: float = 40.0,
):
    """
    Run weather forecast and send area-specific SMS for pre-emptive flood warnings.
    Sends to Area A (Riverside) and Area C (Valley) when flood is predicted.
    """
    try:
        result = weather_service.analyze(current_fill_pct=current_fill_pct)
        warnings = result.get("preemptive_warnings", [])
        modeled  = result.get("modeled_river", [])

        sms_sent  = {}
        notifications = []

        for w in warnings:
            alert_level    = w.get("alert_level", "green")
            areas_affected = w.get("areas_affected", [])
            days_ahead     = w.get("days_ahead", 0)
            day_data       = modeled[days_ahead] if days_ahead < len(modeled) else {}

            msg = build_rain_sms_forecast(day_data, days_ahead)

            for area_id in areas_affected:
                area_info = AREA_CONTACTS.get(area_id)
                if area_info and "FLOOD" in area_info["hazards"]:
                    key  = f"{area_id}_day{days_ahead}"
                    sent = send_area_alerts(msg, area_info["numbers"])
                    sms_sent[key] = sent

            notifications.append({
                "days_ahead":  days_ahead,
                "date":        w["date"],
                "alert_level": alert_level,
                "warning_type":w["warning_type"],
                "areas":       areas_affected,
                "message":     w["message"],
            })

            # Publish to EDA bus
            await event_bus.publish(
                hazard_topic("FLOOD", alert_level),
                {**w, "source": "weather_forecast"},
                source="weather",
            )

        return {
            "status":        "ok",
            "warnings_found":len(warnings),
            "notifications": notifications,
            "sms_sent":      sms_sent,
            "summary":       result.get("summary", {}),
            "timestamp":     datetime.now().isoformat(),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/weather/river-config")
def get_river_config():
    """Return current river/catchment configuration."""
    return {"config": weather_service.config}


@app.post("/weather/river-config")
def update_river_config(
    lat: float = None, lon: float = None,
    warn_pct: float = None, danger_pct: float = None,
    catchment_area_km2: float = None,
):
    """Update river configuration on-the-fly."""
    if lat is not None:                weather_service.config["lat"]                  = lat
    if lon is not None:                weather_service.config["lon"]                  = lon
    if warn_pct is not None:           weather_service.config["warn_pct"]             = warn_pct
    if danger_pct is not None:         weather_service.config["danger_pct"]           = danger_pct
    if catchment_area_km2 is not None: weather_service.config["catchment_area_km2"]   = catchment_area_km2
    weather_service._cache = None   # invalidate cache
    return {"status": "ok", "config": weather_service.config}
