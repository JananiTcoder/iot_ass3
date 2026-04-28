/*
 ╔══════════════════════════════════════════════════════════════╗
 ║     MULTI-HAZARD DISASTER ALERT SYSTEM  — ESP32 Firmware    ║
 ║     Sensors : SW-420 Vibration Sensor only                  ║
 ║     Comms   : USB Serial (NO WiFi, NO HTTP, NO Firebase)    ║
 ║     Alerts  : Earthquake / Flood / Heavy Rain               ║
 ╚══════════════════════════════════════════════════════════════╝

 WIRING:
   SW-420 Vibration Sensor → GPIO 34  (VIBRATION_PIN)
   Green  LED              → GPIO 25
   Yellow LED              → GPIO 26
   Red    LED              → GPIO 27
   Buzzer (optional)       → GPIO 32

 HOW MULTI-HAZARD WORKS WITH ONE SENSOR:
   Earthquake  → high-frequency sharp spike bursts (>3 Hz avg in 10s window)
   Flood/Rain  → slow, rhythmic repeated pulses (river gate sensor tap pattern)
               → OR manual trigger via Serial command: FLOOD / RAIN / QUAKE
   The backend Python script reads this Serial port and routes alerts.
*/

#include <ArduinoJson.h>

// ── PIN CONFIG ────────────────────────────────────────────────
#define VIBRATION_PIN   34
#define LED_GREEN       25
#define LED_YELLOW      26
#define LED_RED         27
#define BUZZER_PIN      32
// ─────────────────────────────────────────────────────────────

// ── TIMING ───────────────────────────────────────────────────
const unsigned long WINDOW_MS     = 10000;  // 10-second analysis window
const unsigned long SEND_DELAY_MS = 500;    // small delay after send
// ─────────────────────────────────────────────────────────────

// ── VIBRATION TRACKING ────────────────────────────────────────
volatile int  vibrationCount = 0;
volatile bool newBurst       = false;
unsigned long lastBurstTime  = 0;
unsigned long burstIntervals[50];  // store inter-pulse gaps
int           burstIdx = 0;

unsigned long startTime;
String        currentMode = "EARTHQUAKE";  // default mode
// ─────────────────────────────────────────────────────────────

void IRAM_ATTR onVibration() {
  vibrationCount++;
  newBurst = true;
}

void setup() {
  Serial.begin(115200);
  delay(500);

  pinMode(VIBRATION_PIN, INPUT);
  pinMode(LED_GREEN,  OUTPUT);
  pinMode(LED_YELLOW, OUTPUT);
  pinMode(LED_RED,    OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);

  attachInterrupt(digitalPinToInterrupt(VIBRATION_PIN), onVibration, RISING);

  // Boot sequence — blink all LEDs
  for (int i = 0; i < 3; i++) {
    digitalWrite(LED_GREEN, HIGH); digitalWrite(LED_YELLOW, HIGH); digitalWrite(LED_RED, HIGH);
    delay(200);
    digitalWrite(LED_GREEN, LOW);  digitalWrite(LED_YELLOW, LOW);  digitalWrite(LED_RED, LOW);
    delay(200);
  }
  digitalWrite(LED_GREEN, HIGH);  // green = system ready

  // Send system info to Python backend via Serial
  Serial.println("{\"type\":\"BOOT\",\"system\":\"MultiHazardAlertSystem\",\"version\":\"2.0\",\"sensor\":\"SW420\",\"modes\":[\"EARTHQUAKE\",\"FLOOD\",\"RAIN\"]}");

  startTime = millis();
}

// ── Classify vibration pattern ────────────────────────────────
String classifyPattern(int count, float freq) {
  /*
   Pattern heuristics (single vibration sensor):
   - EARTHQUAKE : sudden high freq burst → high count in short window
   - FLOOD      : slow, regular taps (river gate sensor contact / water-level float trigger)
                  typically 1-3 pulses per 10s with long gaps → operator taps or float switch
   - RAIN       : moderate irregular pulses (rain gauge tipping bucket OR manual)
   
   In this deployment, mode switching can be forced via Serial command.
   Automatic detection uses frequency fingerprints.
  */
  if (currentMode != "AUTO") return currentMode;

  // Auto-detect from frequency signature
  if (freq >= 2.0)  return "EARTHQUAKE";  // rapid seismic
  if (freq >= 0.3)  return "RAIN";        // moderate repeated
  return "FLOOD";                         // slow / isolated pulses
}

void setLED(String alertLevel) {
  digitalWrite(LED_GREEN,  LOW);
  digitalWrite(LED_YELLOW, LOW);
  digitalWrite(LED_RED,    LOW);

  if (alertLevel == "green") {
    digitalWrite(LED_GREEN, HIGH);
  } else if (alertLevel == "yellow") {
    digitalWrite(LED_YELLOW, HIGH);
  } else if (alertLevel == "orange") {
    digitalWrite(LED_YELLOW, HIGH);
    digitalWrite(LED_RED, HIGH);
    // short beep
    digitalWrite(BUZZER_PIN, HIGH); delay(200); digitalWrite(BUZZER_PIN, LOW);
  } else if (alertLevel == "red") {
    digitalWrite(LED_RED, HIGH);
    // alarm beeps
    for (int i = 0; i < 3; i++) {
      digitalWrite(BUZZER_PIN, HIGH); delay(300);
      digitalWrite(BUZZER_PIN, LOW);  delay(100);
    }
  }
}

void loop() {
  // ── Listen for commands from Python backend ───────────────
  if (Serial.available()) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd == "MODE:EARTHQUAKE") currentMode = "EARTHQUAKE";
    else if (cmd == "MODE:FLOOD") currentMode = "FLOOD";
    else if (cmd == "MODE:RAIN")  currentMode = "RAIN";
    else if (cmd == "MODE:AUTO")  currentMode = "AUTO";
    else if (cmd.startsWith("LED:")) {
      setLED(cmd.substring(4));
    }
    Serial.println("{\"type\":\"ACK\",\"cmd\":\"" + cmd + "\"}");
  }

  // ── Every 10-second window, send a reading ────────────────
  if (millis() - startTime >= WINDOW_MS) {
    float duration  = WINDOW_MS / 1000.0;
    float frequency = vibrationCount / duration;

    String hazardType = classifyPattern(vibrationCount, frequency);

    StaticJsonDocument<256> doc;
    doc["type"]            = "READING";
    doc["hazard"]          = hazardType;
    doc["vibration_count"] = vibrationCount;
    doc["duration"]        = duration;
    doc["frequency"]       = round(frequency * 100) / 100.0;
    doc["timestamp_ms"]    = millis();

    serializeJson(doc, Serial);
    Serial.println();  // newline so Python readline() works

    // Local LED update (green = safe baseline)
    if (frequency < 0.5) {
      setLED("green");
    } else if (frequency < 1.5) {
      setLED("yellow");
    } else if (frequency < 3.0) {
      setLED("orange");
    } else {
      setLED("red");
    }

    // Reset window
    vibrationCount = 0;
    startTime = millis();
  }

  delay(10);
}
