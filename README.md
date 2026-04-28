# 🛡 SENTINEL — Multi-Hazard Disaster Alert System v3.0

**Earthquake · Flood · Heavy Rain | ESP32 + SW-420 | EDA | DSL | AES-256-GCM | Edge/Fog**

## 🆕 What's New in v3.0

| Feature            | v2.0                      | v3.0                                       |
|--------------------|---------------------------|--------------------------------------------|
| Architecture       | Synchronous HTTP          | **EDA async publish/subscribe event bus**  |
| Emergency protocols| Hardcoded Python          | **YAML DSL — edit without code changes**   |
| Message security   | Plaintext                 | **AES-256-GCM + ECDH key exchange**        |
| Deployment         | PC only                   | **Edge/Fog node (Raspberry Pi, Jetson)**   |
| Offline operation  | Requires central          | **Standalone + offline queue + auto-sync** |

## 📁 New Files

| File                    | Description                              |
|-------------------------|------------------------------------------|
| `backend/eda_broker.py` | ★ Event-Driven Architecture bus          |
| `backend/dsl_engine.py` | ★ YAML emergency protocol engine         |
| `backend/encryption.py` | ★ AES-256-GCM + ECDH crypto layer        |
| `backend/edge_node.py`  | ★ Edge/Fog computing node                |
| `backend/protocols.yaml`| ★ DSL rules (auto-created on first run)  |

## ⚡ Quick Start

```bash
pip install -r requirements.txt
cd backend && python3 main.py
# Open frontend/index.html in browser
```

Edge node (Raspberry Pi / simulation):
```bash
python3 edge_node.py --mode hybrid --simulate
python3 edge_node.py --mode hybrid --port /dev/ttyUSB0
```

## ★ Feature 1: EDA — Event-Driven Architecture

Every reading publishes async events. Subscribers react independently.

Topics: `sentinel/earthquake/red`, `sentinel/flood/orange`, `sentinel/alert/critical`, etc.

```python
event_bus.subscribe("sentinel/+/red", my_handler)   # all red alerts
event_bus.subscribe("sentinel/#", my_handler)        # everything
```

API: `GET /events` · `GET /events/stats`

Optional MQTT bridge:
```python
from eda_broker import MQTTBridge
MQTTBridge(host="your-broker").start()
```

## ★ Feature 2: DSL — Emergency Protocols

Edit `protocols.yaml` to define response rules — no Python needed.

```yaml
- protocol: flood_gate_critical
  priority: 1
  cooldown_minutes: 15
  trigger:
    hazard: FLOOD
    level: [orange, red]
    condition: "gate_opened == True and river_level_pct >= 80"
  actions:
    - log: "🔴 FLOOD CRITICAL — {river_level_pct}% capacity"
    - sms_areas: [A, C]
    - broadcast: "FLOOD EMERGENCY: Evacuate riverside immediately."
    - escalate: true
```

Hot-reload (no restart):
```bash
nano backend/protocols.yaml
curl -X POST http://localhost:8000/protocols/reload
```

API: `GET /protocols` · `POST /protocols/reload` · `POST /protocols/test`

## ★ Feature 3: Encryption

```bash
pip install cryptography   # enables AES-256-GCM + ECDH
```

When installed: **AES-256-GCM authenticated encryption** + X25519 ECDH key exchange.
Fallback (stdlib only): **HMAC-SHA256** integrity verification.

Per-area keys with TTL rotation. Encrypted SMS audit log.

API: `GET /crypto/status` · `POST /crypto/rotate` · `GET /crypto/area-key/{id}`

## ★ Feature 4: Edge/Fog Computing

Three modes: `standalone` (fully local), `connected` (central only), `hybrid` (local + sync).

- Local ML inference — no central server needed
- Offline queue — reads buffered to SQLite, synced when back online
- Auto-reconnect and retry (up to 5 attempts per reading)

```bash
python3 edge_node.py --mode hybrid --simulate
python3 edge_node.py --mode standalone --port /dev/ttyUSB0
python3 edge_node.py --central http://192.168.1.100:8000 --mode hybrid
```

## 🔌 Full API Reference

| Method | Endpoint              | Description                    |
|--------|-----------------------|--------------------------------|
| POST   | /sensor/earthquake    | Earthquake data                |
| POST   | /sensor/flood         | Flood data                     |
| POST   | /sensor/rain          | Rain data                      |
| GET    | /readings             | Recent readings                |
| GET    | /alerts               | Orange + red history           |
| GET    | /stats                | Stats                          |
| GET    | /events               | ★ EDA event history            |
| GET    | /events/stats         | ★ EDA stats                    |
| GET    | /protocols            | ★ DSL protocol list            |
| POST   | /protocols/reload     | ★ Hot-reload protocols.yaml    |
| POST   | /protocols/test       | ★ DSL dry-run                  |
| GET    | /crypto/status        | ★ Encryption status            |
| POST   | /crypto/rotate        | ★ Rotate master key            |
| GET    | /crypto/area-key/{id} | ★ Generate area key            |
| GET    | /edge/status          | ★ Edge node info               |

## 🧪 Test

```bash
# Flood critical
curl -X POST http://localhost:8000/sensor/flood \
  -H "Content-Type: application/json" \
  -d '{"river_level_pct":90,"gate_opened":true,"rainfall_mm":40,"duration":10,"vibration_count":3,"frequency":0.3}'

# DSL dry-run
curl -X POST "http://localhost:8000/protocols/test?hazard=FLOOD&level=red&river_level_pct=90&gate_opened=true"

# Crypto
curl http://localhost:8000/crypto/status
```
