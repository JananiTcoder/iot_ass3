"""
dsl_engine.py — Domain-Specific Language for Emergency Response Protocols
=========================================================================
Defines a YAML-based DSL for writing emergency response rules that are
evaluated at runtime against incoming alert events.

DSL Syntax (YAML):

  protocol: flood_critical
  description: "Actions when flood reaches red level"
  trigger:
    hazard: FLOOD
    level: [orange, red]
    condition: "river_level_pct >= 80 or gate_opened == true"
  actions:
    - sms_area: [A, C]
      message: "⚠️ FLOOD RED ALERT. Evacuate low-lying zones immediately."
    - log: "Flood protocol activated — areas A, C notified"
    - escalate_after_minutes: 5
      if_not_resolved: true

Multiple protocols load from protocols.yaml. The engine evaluates each
incoming Event against all loaded protocols and fires matching actions.

Usage:
  from dsl_engine import protocol_engine
  await protocol_engine.evaluate(event, payload)
"""

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import yaml   # pyyaml

logger = logging.getLogger("sentinel.dsl")

# ── DSL file path ──────────────────────────────────────────────────────────
DSL_FILE = os.path.join(os.path.dirname(__file__), "protocols.yaml")


# ── Safe expression evaluator ──────────────────────────────────────────────

_ALLOWED_TOKENS = re.compile(
    r"^[\w\s\d\.\+\-\*\/\%\(\)\<\>\=\!\&\|\_\'\"]+$"
)

def _safe_eval(expression: str, context: dict) -> bool:
    """
    Evaluate a simple boolean expression against a payload context dict.
    Supports: ==, !=, >=, <=, >, <, and, or, not, true, false, numeric literals.
    Only allows safe token characters — no exec, import, etc.
    """
    if not _ALLOWED_TOKENS.match(expression):
        logger.warning(f"DSL: unsafe expression rejected: {expression!r}")
        return False

    # Normalize YAML booleans → Python
    expr = expression.replace("true", "True").replace("false", "False")

    # Build a restricted namespace from payload
    namespace = {k: v for k, v in context.items() if isinstance(k, str)}
    namespace.update({"True": True, "False": False})

    try:
        return bool(eval(expr, {"__builtins__": {}}, namespace))  # noqa: S307
    except Exception as e:
        logger.warning(f"DSL: expression eval failed: {expression!r} → {e}")
        return False


# ── Protocol data model ────────────────────────────────────────────────────

class Protocol:
    """Parsed protocol definition from YAML."""

    def __init__(self, data: dict):
        self.name        = data.get("protocol", "unnamed")
        self.description = data.get("description", "")
        self.enabled     = data.get("enabled", True)
        self.priority    = data.get("priority", 5)   # 1=highest

        trigger = data.get("trigger", {})
        self.trigger_hazard    = [h.upper() for h in _as_list(trigger.get("hazard", []))]
        self.trigger_levels    = [l.lower() for l in _as_list(trigger.get("level",  []))]
        self.trigger_condition = trigger.get("condition", "")

        self.actions: List[dict] = data.get("actions", [])
        self.cooldown_minutes = data.get("cooldown_minutes", 0)
        self._last_fired: Optional[datetime] = None

    def matches(self, hazard: str, level: str, payload: dict) -> bool:
        if not self.enabled:
            return False
        if self.trigger_hazard and hazard.upper() not in self.trigger_hazard:
            return False
        if self.trigger_levels and level.lower() not in self.trigger_levels:
            return False
        if self.trigger_condition:
            if not _safe_eval(self.trigger_condition, payload):
                return False
        # Cooldown check
        if self.cooldown_minutes and self._last_fired:
            elapsed = (datetime.utcnow() - self._last_fired).total_seconds() / 60
            if elapsed < self.cooldown_minutes:
                return False
        return True

    def mark_fired(self):
        self._last_fired = datetime.utcnow()

    def __repr__(self):
        return f"<Protocol {self.name} hazard={self.trigger_hazard} level={self.trigger_levels}>"


def _as_list(v) -> list:
    if v is None:      return []
    if isinstance(v, list): return v
    return [v]


# ── Default protocols (written to file if none exists) ─────────────────────

DEFAULT_PROTOCOLS_YAML = """\
# ============================================================
# SENTINEL Emergency Response Protocols — DSL v1.0
# ============================================================
# Each protocol defines WHEN to act (trigger) and WHAT to do (actions).
# Hazard values  : EARTHQUAKE, FLOOD, RAIN
# Level values   : green, yellow, orange, red
# Conditions     : Python-like boolean using payload field names
# ============================================================

- protocol: earthquake_red_immediate
  description: "Immediate response when earthquake reaches red level"
  priority: 1
  cooldown_minutes: 10
  trigger:
    hazard: EARTHQUAKE
    level: [red]
  actions:
    - log: "🔴 EARTHQUAKE RED — Activating full emergency protocol"
    - sms_areas: [A, B, C]
    - broadcast: "EARTHQUAKE RED ALERT: Magnitude {magnitude}. DROP, COVER, HOLD ON. Evacuate high-rise buildings."
    - escalate: true

- protocol: earthquake_orange_watch
  description: "Orange earthquake — notify riverside and valley zones"
  priority: 2
  cooldown_minutes: 5
  trigger:
    hazard: EARTHQUAKE
    level: [orange]
  actions:
    - log: "🟠 EARTHQUAKE ORANGE — notifying at-risk areas"
    - sms_areas: [A, C]
    - broadcast: "EARTHQUAKE ORANGE ALERT: Tremors detected. Stay alert. Avoid damaged structures."

- protocol: flood_gate_critical
  description: "Immediate flood when gate is open AND river is above 80%"
  priority: 1
  cooldown_minutes: 15
  trigger:
    hazard: FLOOD
    level: [orange, red]
    condition: "gate_opened == True and river_level_pct >= 80"
  actions:
    - log: "🔴 FLOOD CRITICAL — Gate open + river critical. Immediate evacuation."
    - sms_areas: [A, C]
    - broadcast: "FLOOD EMERGENCY: Dam gate opened. River at {river_level_pct}% capacity. EVACUATE RIVERSIDE IMMEDIATELY."
    - escalate: true

- protocol: flood_high_river
  description: "River above 70% — flood watch for riverside zones"
  priority: 2
  cooldown_minutes: 10
  trigger:
    hazard: FLOOD
    level: [orange, red]
    condition: "river_level_pct >= 70"
  actions:
    - log: "🟠 FLOOD WATCH — River level high"
    - sms_areas: [A, C]
    - broadcast: "FLOOD WATCH: River at {river_level_pct}% capacity. Move valuables to upper floors. Avoid crossing streams."

- protocol: rain_extremely_heavy
  description: "Extremely heavy rain — flash flood risk"
  priority: 1
  cooldown_minutes: 10
  trigger:
    hazard: RAIN
    level: [red]
    condition: "rainfall_rate_mmph >= 64.5"
  actions:
    - log: "🔴 EXTREME RAIN — Flash flood risk"
    - sms_areas: [A, B, C]
    - broadcast: "EXTREME RAIN ALERT: {rainfall_rate_mmph:.1f}mm/hr. Flash flood risk. Stay indoors. Do not drive through water."
    - escalate: true

- protocol: rain_heavy
  description: "Heavy rain warning — all areas"
  priority: 3
  cooldown_minutes: 15
  trigger:
    hazard: RAIN
    level: [orange]
    condition: "rainfall_rate_mmph >= 35"
  actions:
    - log: "🟠 HEAVY RAIN — Warning issued"
    - sms_areas: [A, B, C]
    - broadcast: "HEAVY RAIN WARNING: {rainfall_rate_mmph:.1f}mm/hr. Seek shelter. Avoid low-lying roads."

- protocol: all_clear
  description: "All-clear notification when reading returns to green"
  priority: 5
  cooldown_minutes: 30
  trigger:
    hazard: [EARTHQUAKE, FLOOD, RAIN]
    level: [green]
  actions:
    - log: "🟢 ALL CLEAR — {hazard_type} conditions normal"
"""


# ── Protocol Engine ────────────────────────────────────────────────────────

class ProtocolEngine:
    """Loads protocols from YAML and evaluates them against events."""

    def __init__(self, dsl_file: str = DSL_FILE):
        self.dsl_file  = dsl_file
        self.protocols: List[Protocol] = []
        self._load()

    def _load(self):
        """Load (or create default) protocols YAML."""
        if not os.path.exists(self.dsl_file):
            logger.info(f"Creating default protocols: {self.dsl_file}")
            with open(self.dsl_file, "w") as f:
                f.write(DEFAULT_PROTOCOLS_YAML)

        try:
            with open(self.dsl_file) as f:
                data = yaml.safe_load(f)
            self.protocols = [Protocol(p) for p in (data or [])]
            self.protocols.sort(key=lambda p: p.priority)
            logger.info(f"Loaded {len(self.protocols)} emergency protocols")
        except Exception as e:
            logger.error(f"Failed to load protocols: {e}")
            self.protocols = []

    def reload(self):
        """Hot-reload protocols without restarting."""
        self._load()
        logger.info("Protocols reloaded")

    async def evaluate(self, hazard: str, level: str, payload: dict,
                       action_runner=None) -> List[str]:
        """
        Evaluate all protocols for a given hazard/level/payload.
        Returns list of actions that were triggered.
        action_runner: optional async callable(action_dict, payload) → None
        """
        triggered = []
        for proto in self.protocols:
            if proto.matches(hazard, level, payload):
                logger.info(f"DSL MATCH: {proto.name}")
                proto.mark_fired()
                for action in proto.actions:
                    action_str = _render_action(action, payload)
                    triggered.append(f"{proto.name}: {action_str}")
                    if action_runner:
                        await action_runner(action, payload)
                    else:
                        await _default_action_runner(action, payload)
        return triggered

    def list_protocols(self) -> List[dict]:
        return [{
            "name":        p.name,
            "description": p.description,
            "enabled":     p.enabled,
            "priority":    p.priority,
            "trigger_hazard": p.trigger_hazard,
            "trigger_levels": p.trigger_levels,
            "condition":   p.trigger_condition,
            "cooldown_min": p.cooldown_minutes,
        } for p in self.protocols]


def _render_action(action: dict, payload: dict) -> str:
    """Render action dict to a readable string with payload substitution."""
    for k, v in action.items():
        if isinstance(v, str):
            try:
                return f"{k}: {v.format(**payload)}"
            except KeyError:
                return f"{k}: {v}"
    return str(action)


async def _default_action_runner(action: dict, payload: dict):
    """Default action executor used when no custom runner provided."""
    if "log" in action:
        msg = action["log"]
        try:
            msg = msg.format(**payload)
        except KeyError:
            pass
        logger.info(f"[DSL ACTION] {msg}")

    elif "broadcast" in action:
        msg = action["broadcast"]
        try:
            msg = msg.format(**payload)
        except (KeyError, ValueError):
            pass
        logger.info(f"[DSL BROADCAST] {msg}")

    elif "sms_areas" in action:
        areas = action["sms_areas"]
        logger.info(f"[DSL SMS] Would send to areas: {areas}")

    elif "escalate" in action:
        logger.warning(f"[DSL ESCALATE] Escalation triggered for {payload.get('hazard_type','?')}")

    elif "escalate_after_minutes" in action:
        mins = action["escalate_after_minutes"]
        logger.info(f"[DSL ESCALATE TIMER] Will escalate in {mins} min if unresolved")


# ── Singleton ──────────────────────────────────────────────────────────────
protocol_engine = ProtocolEngine()


if __name__ == "__main__":
    import asyncio, json

    async def demo():
        print("=== DSL Engine Demo ===\n")
        print(f"Loaded {len(protocol_engine.protocols)} protocols:\n")
        for p in protocol_engine.list_protocols():
            print(f"  [{p['priority']}] {p['name']}: {p['description']}")

        print("\n--- Evaluating FLOOD RED (gate open, river 92%) ---")
        actions = await protocol_engine.evaluate(
            hazard="FLOOD", level="red",
            payload={"gate_opened": True, "river_level_pct": 92,
                     "rainfall_mm": 30, "hazard_type": "FLOOD"}
        )
        print(f"\nTriggered actions: {len(actions)}")
        for a in actions:
            print(f"  → {a}")

        print("\n--- Evaluating RAIN RED (70mm/hr) ---")
        actions = await protocol_engine.evaluate(
            hazard="RAIN", level="red",
            payload={"rainfall_rate_mmph": 70, "hazard_type": "RAIN"}
        )
        print(f"\nTriggered actions: {len(actions)}")
        for a in actions:
            print(f"  → {a}")

    asyncio.run(demo())
