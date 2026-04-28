"""
serial_reader.py — Reads ESP32 over USB Serial and forwards to backend API.
No WiFi on ESP32 side. This script is the bridge between USB and the Python API.

Usage:
    python3 serial_reader.py
    python3 serial_reader.py --port COM5        (Windows)
    python3 serial_reader.py --port /dev/ttyUSB0 (Linux)
"""
import serial
import serial.tools.list_ports
import requests
import time
import json
import argparse
import sys
from datetime import datetime

BACKEND_URL = "http://localhost:8000"
BAUD_RATE   = 115200

def auto_detect_port():
    """Auto-detect ESP32 USB port."""
    ports = serial.tools.list_ports.comports()
    for p in ports:
        desc = (p.description or "").lower()
        if any(k in desc for k in ["cp210", "ch340", "ftdi", "usb", "uart", "esp"]):
            print(f"  → Auto-detected ESP32 on: {p.device}")
            return p.device
    if ports:
        print(f"  → Using first available port: {ports[0].device}")
        return ports[0].device
    return None

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default=None, help="Serial port (e.g. COM5 or /dev/ttyUSB0)")
    args = parser.parse_args()

    port = args.port or auto_detect_port()
    if not port:
        print("❌ No serial port found. Connect ESP32 via USB and retry.")
        sys.exit(1)

    print(f"\n🔌 Connecting to ESP32 on {port} @ {BAUD_RATE} baud...")
    try:
        ser = serial.Serial(port, BAUD_RATE, timeout=3)
    except Exception as e:
        print(f"❌ Cannot open {port}: {e}")
        sys.exit(1)

    print("✅ Serial connected. Waiting for ESP32 data...\n")
    time.sleep(2)  # Let ESP32 boot

    while True:
        try:
            raw = ser.readline().decode("utf-8", errors="ignore").strip()
            if not raw:
                continue

            # Parse JSON from ESP32
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                # Non-JSON debug output — just print it
                print(f"[ESP32] {raw}")
                continue

            msg_type = msg.get("type", "")

            if msg_type == "BOOT":
                print(f"✅ ESP32 BOOT: {msg}")
                continue

            if msg_type == "ACK":
                continue

            if msg_type == "READING":
                hazard  = msg.get("hazard", "EARTHQUAKE")
                freq    = msg.get("frequency", 0)
                count   = msg.get("vibration_count", 0)
                duration= msg.get("duration", 10)

                ts = datetime.now().strftime("%H:%M:%S")
                print(f"[{ts}] 📡 {hazard} | count={count} | freq={freq:.2f} Hz")

                # POST to correct backend endpoint based on hazard type
                endpoint_map = {
                    "EARTHQUAKE": "/sensor/earthquake",
                    "FLOOD":      "/sensor/flood",
                    "RAIN":       "/sensor/rain",
                }
                endpoint = BACKEND_URL + endpoint_map.get(hazard, "/sensor/earthquake")

                payload = {
                    "vibration_count": count,
                    "duration":        duration,
                    "frequency":       freq,
                    "hazard_type":     hazard,
                }

                try:
                    resp = requests.post(endpoint, json=payload, timeout=5)
                    result = resp.json()
                    level  = result.get("alert_level", "green").upper()
                    conf   = result.get("confidence", 0)
                    sms    = result.get("sms_sent", False)

                    emoji = {"GREEN": "🟢", "YELLOW": "🟡", "ORANGE": "🟠", "RED": "🔴"}.get(level, "⚪")
                    print(f"         {emoji} Alert: {level} ({conf:.1f}%) | SMS: {'✅' if sms else '—'}")

                    # Send LED command back to ESP32
                    led_cmd = f"LED:{level.lower()}\n"
                    ser.write(led_cmd.encode())

                except requests.exceptions.ConnectionError:
                    print(f"         ⚠️  Backend not running at {BACKEND_URL}")
                except Exception as e:
                    print(f"         ❌ {e}")

        except serial.SerialException as e:
            print(f"\n❌ Serial disconnected: {e}")
            print("Attempting reconnect in 5s...")
            time.sleep(5)
            try:
                ser = serial.Serial(port, BAUD_RATE, timeout=3)
                print("✅ Reconnected!")
            except:
                pass

        except KeyboardInterrupt:
            print("\n👋 Stopped by user.")
            ser.close()
            sys.exit(0)

        except Exception as e:
            print(f"⚠️  Unexpected error: {e}")
            time.sleep(1)

if __name__ == "__main__":
    main()
