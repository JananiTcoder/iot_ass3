# SENTINEL v3 — Weather-Based Flood Prediction

## New Feature: 7-Day Flood Prediction

The system now fetches live 7-day rainfall forecasts from **Open-Meteo** (free, no API key required)
and runs a physics-based **river fill model** to predict flood risk BEFORE the river overflows.

### How It Works

1. **Fetch** — `GET /weather/forecast?current_fill_pct=40` pulls 7-day hourly + daily rain data
2. **Model** — Water-balance equation: `fill% += (rainfall × catchment × runoff − outflow) / river_volume`
3. **Warn** — Pre-emptive warnings generated when fill is predicted to cross 70%, 90%, or 100%
4. **Notify** — `POST /weather/notify` sends area-specific SMS to Riverside (A) and Valley (C) zones

### Example

Chennai on Monday: 30% rain chance, 5mm expected → river at 42%  
Wednesday: 90% chance, 65mm → river predicted at 78% (FLOOD WATCH sent)  
Thursday: 95% chance, 80mm → river predicted at 108% (FLOOD CRITICAL — SMS to Area A, C)

### API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/weather/forecast` | GET | 7-day forecast + river model + warnings |
| `/weather/notify` | POST | Send area SMS for predicted floods |
| `/weather/river-config` | GET/POST | View/update river catchment config |

### Query Params for `/weather/forecast`

- `current_fill_pct` — Current river fill level (0-100%), default 40
- `force_refresh` — Bypass 30-min cache, default false

### River Configuration

Edit `RIVER_CONFIG` in `backend/weather_forecast.py`:
- `lat`, `lon` — Location for weather data (default: Chennai 13.08, 80.27)
- `catchment_area_km2` — River drainage area
- `warn_pct` — Fill % to trigger WATCH (default: 70)
- `danger_pct` — Fill % to trigger WARNING (default: 90)

### Dashboard

The left sidebar now shows:
- **RIVER MODEL** tab — 7-day bar chart of predicted river fill %
- **DAILY RAIN** tab — Day-by-day rain forecast grid
- **⚠️ WARNINGS** tab — Pre-emptive flood warnings with affected areas
- **LOAD FORECAST** button — Fetches live data
- **NOTIFY AREAS** button — Sends SMS warnings to affected zones
