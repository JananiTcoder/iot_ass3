"""
eda_broker.py — Event-Driven Architecture (EDA) Layer
======================================================
Implements an async publish/subscribe event bus for SENTINEL.
All hazard readings publish events; subscribers (SMS, DSL engine, logger)
react independently — fully decoupled, low-latency.

Topics:
  sentinel/earthquake/green|yellow|orange|red
  sentinel/flood/green|yellow|orange|red
  sentinel/rain/green|yellow|orange|red
  sentinel/alert/critical      ← orange + red only (cross-hazard)
  sentinel/predict/request     ← prediction pipeline trigger
  sentinel/predict/result      ← ML result published back

Usage (standalone MQTT broker mode):
  python3 eda_broker.py            ← starts embedded broker on port 1883

Usage (as library in main.py):
  from eda_broker import event_bus
  await event_bus.publish("sentinel/flood/red", payload)
  event_bus.subscribe("sentinel/alert/critical", my_handler)
"""

import asyncio
import json
import logging
from collections import defaultdict
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
import threading

logger = logging.getLogger("sentinel.eda")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [EDA] %(message)s")


# ── In-process async event bus (no external broker needed) ─────────────────

class Event:
    """Immutable event envelope."""
    __slots__ = ("topic", "payload", "timestamp", "source", "severity")

    def __init__(self, topic: str, payload: dict, source: str = "system"):
        self.topic     = topic
        self.payload   = payload
        self.timestamp = datetime.utcnow().isoformat() + "Z"
        self.source    = source
        # Derive severity from topic tail: green/yellow/orange/red
        tail = topic.rsplit("/", 1)[-1]
        self.severity  = tail if tail in ("green","yellow","orange","red") else "info"

    def to_dict(self) -> dict:
        return {
            "topic":     self.topic,
            "payload":   self.payload,
            "timestamp": self.timestamp,
            "source":    self.source,
            "severity":  self.severity,
        }

    def __repr__(self):
        return f"<Event topic={self.topic} severity={self.severity}>"


class EventBus:
    """
    Async publish/subscribe event bus with wildcard topic matching.

    Topic syntax: sentinel/<hazard>/<level>
    Wildcard '#' matches everything below a prefix:
      sentinel/#          → all sentinel events
      sentinel/flood/#    → all flood events
    Wildcard '+' matches exactly one segment:
      sentinel/+/red      → any hazard at red level
    """

    def __init__(self):
        self._subs: Dict[str, List[Callable]] = defaultdict(list)
        self._lock  = threading.Lock()
        self._queue: asyncio.Queue = None          # set on first async use
        self._history: List[Event] = []
        self._max_history = 200
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ── Subscription management ──────────────────────────────────────────

    def subscribe(self, topic_pattern: str, handler: Callable) -> None:
        """Register a sync or async handler for a topic pattern."""
        with self._lock:
            self._subs[topic_pattern].append(handler)
        logger.info(f"Subscribed: {topic_pattern} → {handler.__name__}")

    def unsubscribe(self, topic_pattern: str, handler: Callable) -> None:
        with self._lock:
            lst = self._subs.get(topic_pattern, [])
            if handler in lst:
                lst.remove(handler)

    def _matches(self, pattern: str, topic: str) -> bool:
        """MQTT-style wildcard matching."""
        if pattern == topic:
            return True
        pat_parts   = pattern.split("/")
        top_parts   = topic.split("/")
        pi, ti = 0, 0
        while pi < len(pat_parts) and ti < len(top_parts):
            p = pat_parts[pi]
            if p == "#":
                return True          # matches rest
            if p != "+" and p != top_parts[ti]:
                return False
            pi += 1; ti += 1
        return pi == len(pat_parts) and ti == len(top_parts)

    def _matching_handlers(self, topic: str) -> List[Callable]:
        handlers = []
        with self._lock:
            for pattern, hs in self._subs.items():
                if self._matches(pattern, topic):
                    handlers.extend(hs)
        return handlers

    # ── Publishing ───────────────────────────────────────────────────────

    async def publish(self, topic: str, payload: dict, source: str = "system") -> None:
        """Publish an event and fan out to all matching subscribers."""
        event = Event(topic, payload, source)

        # Store in history ring buffer
        self._history.append(event)
        if len(self._history) > self._max_history:
            self._history.pop(0)

        logger.info(f"EVENT  {topic}  severity={event.severity}")

        handlers = self._matching_handlers(topic)
        if not handlers:
            logger.debug(f"No subscribers for {topic}")
            return

        tasks = []
        for h in handlers:
            if asyncio.iscoroutinefunction(h):
                tasks.append(asyncio.create_task(h(event)))
            else:
                # Run sync handlers in thread pool to avoid blocking
                loop = asyncio.get_event_loop()
                tasks.append(loop.run_in_executor(None, h, event))

        # Fire-and-forget; collect exceptions without crashing
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r, h in zip(results, handlers):
            if isinstance(r, Exception):
                logger.error(f"Handler {h.__name__} raised: {r}")

    def publish_sync(self, topic: str, payload: dict, source: str = "system") -> None:
        """Thread-safe sync wrapper — posts to the running loop."""
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.run_coroutine_threadsafe(
                    self.publish(topic, payload, source), loop
                )
            else:
                loop.run_until_complete(self.publish(topic, payload, source))
        except RuntimeError:
            # No event loop — just log
            logger.warning(f"publish_sync called without running event loop: {topic}")

    # ── History / introspection ──────────────────────────────────────────

    def get_history(self, topic_filter: str = None, limit: int = 50) -> List[dict]:
        history = list(reversed(self._history))
        if topic_filter:
            history = [e for e in history if self._matches(topic_filter, e.topic)]
        return [e.to_dict() for e in history[:limit]]

    def get_stats(self) -> dict:
        counts: Dict[str, int] = defaultdict(int)
        for e in self._history:
            counts[e.severity] += 1
        return {
            "total_events":  len(self._history),
            "by_severity":   dict(counts),
            "subscriptions": {p: len(hs) for p, hs in self._subs.items()},
        }


# ── Singleton bus used across the app ──────────────────────────────────────
event_bus = EventBus()


# ── Built-in subscribers ────────────────────────────────────────────────────

async def _log_critical_events(event: Event):
    """Logs every orange/red alert with a prominent banner."""
    p = event.payload
    hazard = p.get("hazard_type", "UNKNOWN")
    level  = p.get("alert_level", event.severity).upper()
    conf   = p.get("confidence", 0)
    logger.warning(
        f"🚨 CRITICAL ALERT | {hazard} | {level} | {conf:.1f}% | {event.timestamp}"
    )


async def _predict_request_handler(event: Event):
    """
    Handles sentinel/predict/request events.
    Publishes the result back on sentinel/predict/result.
    """
    from predict import predict_earthquake_alert
    p = event.payload
    try:
        alert_level, confidence, probs = predict_earthquake_alert(
            p["magnitude"], p["depth"], p["cdi"], p["mmi"], p["sig"]
        )
        await event_bus.publish("sentinel/predict/result", {
            "request_id": p.get("request_id"),
            "alert_level": alert_level,
            "confidence":  confidence,
            "probabilities": probs,
        }, source="ml_engine")
    except Exception as e:
        logger.error(f"Prediction failed: {e}")


# Register built-in subscribers
event_bus.subscribe("sentinel/alert/critical",    _log_critical_events)
event_bus.subscribe("sentinel/+/orange",          _log_critical_events)
event_bus.subscribe("sentinel/+/red",             _log_critical_events)
event_bus.subscribe("sentinel/predict/request",   _predict_request_handler)


# ── Helper: build topic from hazard result ──────────────────────────────────

def hazard_topic(hazard_type: str, alert_level: str) -> str:
    """e.g. hazard_topic('FLOOD', 'orange') → 'sentinel/flood/orange'"""
    return f"sentinel/{hazard_type.lower()}/{alert_level.lower()}"


def critical_topic() -> str:
    return "sentinel/alert/critical"


# ── Optional: External MQTT bridge (requires paho-mqtt) ─────────────────────

class MQTTBridge:
    """
    Bridges the internal EventBus to an external MQTT broker (e.g. Mosquitto).
    Runs as a background thread. Optional — system works without it.

    Usage:
        bridge = MQTTBridge(host="localhost", port=1883)
        bridge.start()
    """
    def __init__(self, host: str = "localhost", port: int = 1883,
                 username: str = None, password: str = None):
        self.host     = host
        self.port     = port
        self.username = username
        self.password = password
        self._client  = None
        self._thread  = None

    def start(self):
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            logger.warning("paho-mqtt not installed — MQTT bridge disabled. pip install paho-mqtt")
            return

        self._client = mqtt.Client(client_id="sentinel-bridge")
        if self.username:
            self._client.username_pw_set(self.username, self.password)

        def on_connect(client, userdata, flags, rc):
            if rc == 0:
                logger.info(f"MQTT bridge connected to {self.host}:{self.port}")
            else:
                logger.error(f"MQTT connect failed: rc={rc}")

        self._client.on_connect = on_connect

        def forward_to_mqtt(event: Event):
            msg = json.dumps(event.to_dict())
            self._client.publish(event.topic, msg, qos=1, retain=False)

        # Subscribe to everything and forward
        event_bus.subscribe("sentinel/#", forward_to_mqtt)

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            self._client.connect(self.host, self.port, keepalive=60)
            self._client.loop_forever()
        except Exception as e:
            logger.error(f"MQTT bridge error: {e}")


# ── Standalone: print event bus stats ──────────────────────────────────────

if __name__ == "__main__":
    import asyncio

    async def demo():
        print("SENTINEL EDA Broker — Demo Mode\n")

        # Demo handler
        async def my_handler(event: Event):
            print(f"  ✅ Received: {event.topic} | {event.payload}")

        event_bus.subscribe("sentinel/#", my_handler)

        # Simulate a flood alert
        await event_bus.publish("sentinel/flood/red", {
            "hazard_type":    "FLOOD",
            "alert_level":    "red",
            "confidence":     99.0,
            "river_level_pct": 92,
            "gate_opened":    True,
        }, source="demo")

        # Simulate earthquake
        await event_bus.publish("sentinel/earthquake/orange", {
            "hazard_type": "EARTHQUAKE",
            "alert_level": "orange",
            "confidence":  87.5,
            "magnitude":   7.2,
        }, source="demo")

        await asyncio.sleep(0.1)
        print("\nEvent bus stats:", json.dumps(event_bus.get_stats(), indent=2))

    asyncio.run(demo())
