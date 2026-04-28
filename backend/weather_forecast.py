"""
weather_forecast.py — Weather-Based Flood Prediction Engine
============================================================
Fetches 7-day rainfall forecast from Open-Meteo (free, no API key needed).
Models river fill percentage based on cumulative rainfall + runoff physics.
Generates pre-emptive flood warnings BEFORE the river actually fills up.

Key Features:
  • 7-day hourly rain forecast → cumulative river fill % per day
  • Flood risk scoring: chance of river fill crossing 70%/90%/100% thresholds
  • Pre-emptive alerts: warns areas N days BEFORE predicted flooding
  • Embankment breach risk model (sustained high water + heavy rain combo)
  • Integrates with EDA broker — publishes weather events
  • Area-specific notifications based on hazard coverage

Open-Meteo API (free, no key required):
  https://api.open-meteo.com/v1/forecast?latitude=...&longitude=...&hourly=precipitation_probability,rain&daily=precipitation_sum,precipitation_probability_max&forecast_days=7&timezone=auto
"""

import asyncio
import logging
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger("sentinel.weather")

# ── River / catchment configuration ────────────────────────────────────────
# These constants model a typical South Indian river (e.g. Adyar, Chennai)
# Tune per actual river/catchment size.

RIVER_CONFIG = {
    "name":              "River Monitor",
    "lat":               13.0827,     # Chennai default
    "lon":               80.2707,
    "catchment_area_km2": 5000,       # drainage area
    "river_volume_mcm":   50,         # million cubic metres at full capacity
    "runoff_coefficient": 0.65,       # fraction of rain that enters river
    "base_flow_mcm_day":  0.5,        # minimum daily outflow (dry weather)
    "flood_gate_capacity_mcm_day": 8, # max controlled release
    "embankment_height_m": 3.5,       # embankment top
    "warn_pct":    70,   # river % that triggers WATCH
    "danger_pct":  90,   # river % that triggers WARNING
    "critical_pct":100,  # 100% = overflow / flood
}

# ── Open-Meteo API ──────────────────────────────────────────────────────────

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

def fetch_forecast(lat: float, lon: float) -> Optional[dict]:
    """
    Fetch 7-day hourly + daily rainfall forecast from Open-Meteo.
    Returns raw API response dict, or None on error.
    """
    params = {
        "latitude":   lat,
        "longitude":  lon,
        "hourly":     "precipitation,precipitation_probability,rain,showers,windspeed_10m",
        "daily":      "precipitation_sum,precipitation_probability_max,rain_sum,windspeed_10m_max",
        "forecast_days": 7,
        "timezone":   "auto",
    }
    try:
        resp = requests.get(OPEN_METEO_URL, params=params, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logger.error(f"Open-Meteo fetch failed: {e}")
        return None


def parse_daily_forecast(raw: dict) -> List[dict]:
    """
    Parse daily summary from Open-Meteo response.
    Returns list of dicts (one per day) with:
      date, rain_mm, precip_mm, rain_probability_pct, wind_kmh
    """
    daily = raw.get("daily", {})
    dates  = daily.get("time", [])
    rain   = daily.get("rain_sum",       [0]*7)
    precip = daily.get("precipitation_sum", [0]*7)
    prob   = daily.get("precipitation_probability_max", [0]*7)
    wind   = daily.get("windspeed_10m_max", [0]*7)

    days = []
    for i, d in enumerate(dates):
        days.append({
            "date":             d,
            "rain_mm":          float(rain[i]  or 0),
            "precip_mm":        float(precip[i] or 0),
            "rain_prob_pct":    float(prob[i]  or 0),
            "wind_kmh":         float(wind[i]  or 0),
        })
    return days


def parse_hourly_forecast(raw: dict) -> List[dict]:
    """Parse hourly precipitation from Open-Meteo for intra-day analysis."""
    hourly = raw.get("hourly", {})
    times  = hourly.get("time", [])
    rain   = hourly.get("rain", [])
    precip = hourly.get("precipitation", [])
    prob   = hourly.get("precipitation_probability", [])

    hours = []
    for i, t in enumerate(times):
        hours.append({
            "time":      t,
            "rain_mm":   float(rain[i]  if i < len(rain)  else 0) or 0,
            "precip_mm": float(precip[i] if i < len(precip) else 0) or 0,
            "prob_pct":  float(prob[i]  if i < len(prob)  else 0) or 0,
        })
    return hours


# ── River fill physics model ────────────────────────────────────────────────

def model_river_fill(
    daily_forecast: List[dict],
    current_fill_pct: float = 40.0,
    config: dict = None,
) -> List[dict]:
    """
    Model river fill % for each forecast day using a simple water-balance model.

    Water balance (daily):
      inflow   = rain_mm × catchment_area × runoff_coeff  [MCM]
      outflow  = base_flow + gate_release (if fill > warn_pct)          [MCM]
      delta    = inflow - outflow
      fill_pct += delta / river_volume × 100

    Returns list of dicts per day:
      date, rain_mm, rain_prob_pct, inflow_mcm, outflow_mcm,
      fill_pct, delta_pct, risk_level, alert_message
    """
    cfg = config or RIVER_CONFIG
    ca  = cfg["catchment_area_km2"]
    rv  = cfg["river_volume_mcm"]
    rc  = cfg["runoff_coefficient"]
    bf  = cfg["base_flow_mcm_day"]
    gc  = cfg["flood_gate_capacity_mcm_day"]

    fill = current_fill_pct
    results = []

    for day in daily_forecast:
        rain_mm   = day["rain_mm"]
        prob      = day["rain_prob_pct"]

        # Effective rainfall weighted by probability
        eff_rain_mm = rain_mm * (prob / 100.0)

        # Inflow: rain × area × runoff coeff (1mm/km² = 0.001 MCM)
        inflow_mcm = eff_rain_mm * ca * rc * 0.001

        # Outflow: base always; extra gate release when river is high
        outflow_mcm = bf
        if fill >= cfg["warn_pct"]:
            # Open gates proportional to overfill
            gate_pct    = min(1.0, (fill - cfg["warn_pct"]) / 30.0)
            outflow_mcm += gc * gate_pct

        # Volume delta → fill % change
        delta_mcm  = inflow_mcm - outflow_mcm
        delta_pct  = (delta_mcm / rv) * 100.0
        fill      += delta_pct
        fill       = max(0.0, min(fill, 120.0))   # allow overflow > 100%

        # Risk classification
        if fill >= cfg["critical_pct"]:
            risk_level = "critical"
            msg = f"🔴 FLOOD — River overflowing ({fill:.0f}% capacity)"
        elif fill >= cfg["danger_pct"]:
            risk_level = "high"
            msg = f"🟠 FLOOD RISK — River at {fill:.0f}% (danger zone)"
        elif fill >= cfg["warn_pct"]:
            risk_level = "elevated"
            msg = f"🟡 FLOOD WATCH — River at {fill:.0f}% (watch zone)"
        else:
            risk_level = "normal"
            msg = f"🟢 Normal — River at {fill:.0f}%"

        results.append({
            "date":         day["date"],
            "rain_mm":      round(rain_mm, 1),
            "rain_prob_pct":round(prob, 0),
            "inflow_mcm":   round(inflow_mcm, 2),
            "outflow_mcm":  round(outflow_mcm, 2),
            "fill_pct":     round(min(fill, 120), 1),
            "delta_pct":    round(delta_pct, 1),
            "risk_level":   risk_level,
            "alert_message":msg,
        })

    return results


# ── Pre-emptive warning generator ──────────────────────────────────────────

def generate_preemptive_warnings(
    modeled_days: List[dict],
    today_fill: float = 40.0,
) -> List[dict]:
    """
    Look ahead through modeled days and generate pre-emptive warnings
    when river is predicted to cross thresholds in future days.

    Returns list of warning dicts:
      days_ahead, date, predicted_fill_pct, warning_type, message, areas_affected
    """
    warnings = []
    thresholds_hit: set = set()

    for i, day in enumerate(modeled_days):
        fill = day["fill_pct"]
        date = day["date"]
        ahead = i  # day 0 = today, day 1 = tomorrow, etc.

        if fill >= 100 and "critical" not in thresholds_hit:
            thresholds_hit.add("critical")
            warnings.append({
                "days_ahead":        ahead,
                "date":              date,
                "predicted_fill_pct":fill,
                "warning_type":      "PRE_FLOOD_CRITICAL",
                "alert_level":       "red",
                "message": (
                    f"⚠️ FLOOD PREDICTED in {ahead} day(s) ({date}). "
                    f"River projected to reach {fill:.0f}% capacity. "
                    f"Embankment overflow expected. EVACUATE LOW-LYING AREAS."
                ),
                "areas_affected": ["A", "C"],
                "action_required": "Mandatory evacuation advisory for riverside zones.",
            })

        elif fill >= 90 and "high" not in thresholds_hit:
            thresholds_hit.add("high")
            warnings.append({
                "days_ahead":        ahead,
                "date":              date,
                "predicted_fill_pct":fill,
                "warning_type":      "PRE_FLOOD_WARNING",
                "alert_level":       "orange",
                "message": (
                    f"⚠️ FLOOD RISK in {ahead} day(s) ({date}). "
                    f"River projected at {fill:.0f}%. High flood probability. "
                    f"Move belongings to upper floors. Avoid embankment areas."
                ),
                "areas_affected": ["A", "C"],
                "action_required": "Flood readiness — prepare evacuation.",
            })

        elif fill >= 70 and "elevated" not in thresholds_hit:
            thresholds_hit.add("elevated")
            warnings.append({
                "days_ahead":        ahead,
                "date":              date,
                "predicted_fill_pct":fill,
                "warning_type":      "FLOOD_WATCH",
                "alert_level":       "yellow",
                "message": (
                    f"🟡 FLOOD WATCH: River predicted at {fill:.0f}% in {ahead} day(s) ({date}). "
                    f"Heavy rain expected. Monitor water levels closely."
                ),
                "areas_affected": ["A"],
                "action_required": "Monitor river levels; avoid camping near banks.",
            })

    return warnings


def build_rain_sms_forecast(day: dict, ahead: int) -> str:
    """Build SMS text for a specific forecast day warning."""
    day_label = "TODAY" if ahead == 0 else ("TOMORROW" if ahead == 1 else f"In {ahead} days")
    level_map = {
        "critical": "🔴",
        "high":     "🟠",
        "elevated": "🟡",
        "normal":   "🟢",
    }
    icon = level_map.get(day["risk_level"], "⚪")
    return (
        f"{icon} SENTINEL FLOOD FORECAST\n"
        f"{day_label} ({day['date']})\n"
        f"Rain: {day['rain_mm']}mm ({day['rain_prob_pct']:.0f}% chance)\n"
        f"River fill: {day['fill_pct']:.0f}%\n"
        f"Status: {day['alert_message']}\n"
        f"⚠️ Stay alert. Follow SENTINEL updates."
    )


# ── Main weather service ────────────────────────────────────────────────────

class WeatherFloodService:
    """
    High-level service: fetches forecast, models river, returns full analysis.
    Called by the FastAPI backend on demand or on a schedule.
    """

    def __init__(self, config: dict = None):
        self.config = config or RIVER_CONFIG
        self._cache: Optional[dict] = None
        self._cache_ts: Optional[datetime] = None
        self._cache_ttl_minutes = 30

    def _is_cache_valid(self) -> bool:
        if not self._cache or not self._cache_ts:
            return False
        age = (datetime.utcnow() - self._cache_ts).total_seconds() / 60
        return age < self._cache_ttl_minutes

    def analyze(
        self,
        current_fill_pct: float = 40.0,
        force_refresh: bool = False,
    ) -> dict:
        """
        Full analysis pipeline.
        Returns:
          location, current_fill_pct, daily_forecast, modeled_river,
          preemptive_warnings, summary, fetched_at
        """
        if not force_refresh and self._is_cache_valid():
            # Update current fill and re-run model on cached data
            cached = self._cache.copy()
            if abs(cached.get("current_fill_pct", 0) - current_fill_pct) < 1.0:
                return cached

        lat = self.config["lat"]
        lon = self.config["lon"]

        raw = fetch_forecast(lat, lon)

        if raw is None:
            # Fallback: synthetic data when offline
            logger.warning("Using synthetic forecast (Open-Meteo unavailable)")
            daily_forecast = _synthetic_forecast()
            source = "synthetic"
        else:
            daily_forecast = parse_daily_forecast(raw)
            source = "open-meteo"

        modeled = model_river_fill(daily_forecast, current_fill_pct, self.config)
        warnings = generate_preemptive_warnings(modeled, current_fill_pct)

        # Summarise worst day
        worst = max(modeled, key=lambda d: d["fill_pct"])
        total_rain = sum(d["rain_mm"] for d in daily_forecast)

        result = {
            "location": {
                "name":    self.config.get("name", "River Monitor"),
                "lat":     lat,
                "lon":     lon,
            },
            "current_fill_pct":   current_fill_pct,
            "daily_forecast":     daily_forecast,
            "modeled_river":      modeled,
            "preemptive_warnings":warnings,
            "summary": {
                "total_7day_rain_mm":    round(total_rain, 1),
                "worst_fill_pct":        worst["fill_pct"],
                "worst_fill_date":       worst["date"],
                "worst_risk_level":      worst["risk_level"],
                "flood_predicted":       worst["fill_pct"] >= 100,
                "warnings_count":        len(warnings),
                "highest_alert_level":   _highest_level(warnings),
            },
            "source":     source,
            "fetched_at": datetime.utcnow().isoformat() + "Z",
        }

        self._cache    = result
        self._cache_ts = datetime.utcnow()
        return result


def _highest_level(warnings: List[dict]) -> str:
    order = ["green", "yellow", "orange", "red"]
    highest = "green"
    for w in warnings:
        lvl = w.get("alert_level", "green")
        if order.index(lvl) > order.index(highest):
            highest = lvl
    return highest


def _synthetic_forecast() -> List[dict]:
    """
    Realistic synthetic 7-day forecast for Chennai monsoon season.
    Used as fallback when internet is unavailable.
    """
    today = datetime.now()
    data = [
        # (rain_mm, prob_pct, wind_kmh)
        (5,   30,  18),
        (12,  55,  22),
        (38,  80,  28),  # heavy rain day
        (65,  90,  35),  # very heavy rain — river risk
        (80,  95,  40),  # extreme rain — flood day
        (45,  85,  30),
        (20,  60,  20),
    ]
    result = []
    for i, (rain, prob, wind) in enumerate(data):
        d = (today + timedelta(days=i)).strftime("%Y-%m-%d")
        result.append({
            "date": d,
            "rain_mm": rain,
            "precip_mm": rain * 1.05,
            "rain_prob_pct": prob,
            "wind_kmh": wind,
        })
    return result


# ── Singleton ───────────────────────────────────────────────────────────────
weather_service = WeatherFloodService()


if __name__ == "__main__":
    """Quick CLI test"""
    print("=== SENTINEL Weather Flood Prediction ===\n")
    result = weather_service.analyze(current_fill_pct=42.0)

    print(f"Location: {result['location']['name']} ({result['location']['lat']}, {result['location']['lon']})")
    print(f"Source:   {result['source']}")
    print(f"Current river fill: {result['current_fill_pct']}%\n")

    print("7-Day Forecast + River Model:")
    print(f"{'Date':<12} {'Rain(mm)':<10} {'Prob%':<8} {'Fill%':<8} {'Risk'}")
    print("-" * 55)
    for d in result["modeled_river"]:
        print(f"{d['date']:<12} {d['rain_mm']:<10.1f} {d['rain_prob_pct']:<8.0f} {d['fill_pct']:<8.1f} {d['risk_level']}")

    print(f"\nSummary: {result['summary']}")
    print(f"\nPre-emptive Warnings ({len(result['preemptive_warnings'])}):")
    for w in result["preemptive_warnings"]:
        print(f"  [{w['alert_level'].upper()}] Day+{w['days_ahead']}: {w['message'][:80]}...")
