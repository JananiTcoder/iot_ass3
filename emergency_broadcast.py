"""
Emergency Broadcast System — SMS + Voice Calls
================================================
Sends both SMS and makes voice calls to recipients simultaneously.
Voice calls bypass Indian carrier SMS blocking — phone WILL ring!

Requirements:
    pip install twilio cryptography python-dotenv

Setup:
    Create a .env file with:
        TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
        TWILIO_AUTH_TOKEN=your_auth_token_here
        TWILIO_FROM_NUMBER=+15674595278
"""

import os
import json
import time
import hashlib
import logging
import threading
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict
from typing import List, Optional
from dotenv import load_dotenv
from twilio.rest import Client
from twilio.twiml.voice_response import VoiceResponse
from twilio.base.exceptions import TwilioRestException
from cryptography.fernet import Fernet

# ─── Load environment ──────────────────────────────────────────────────────────
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("EmergencyBroadcast")

# Suppress noisy Twilio HTTP logs
logging.getLogger("twilio.http_client").setLevel(logging.WARNING)


# ─── Data Models ───────────────────────────────────────────────────────────────

@dataclass
class Recipient:
    name: str
    phone: str        # E.164 format: +919876543210
    role: str = "responder"
    active: bool = True


@dataclass
class AlertResult:
    recipient: Recipient
    sms_status: str             # "sent" | "failed" | "skipped"
    call_status: str            # "initiated" | "failed" | "skipped"
    sms_sid: Optional[str] = None
    call_sid: Optional[str] = None
    sms_error: Optional[str] = None
    call_error: Optional[str] = None
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


@dataclass
class BroadcastReport:
    incident_id: str
    alert_type: str
    message: str
    total: int
    sms_sent: int
    sms_failed: int
    calls_initiated: int
    calls_failed: int
    results: List[AlertResult]
    started_at: str
    completed_at: str
    duration_seconds: float


# ─── Encryption Helper ─────────────────────────────────────────────────────────

class MessageEncryptor:
    def __init__(self, key: Optional[bytes] = None):
        self.key = key or Fernet.generate_key()
        self.cipher = Fernet(self.key)
        logger.info(f"Encryption key (save this!): {self.key.decode()}")

    def encrypt(self, message: str) -> str:
        return self.cipher.encrypt(message.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self.cipher.decrypt(token.encode()).decode()


# ─── Core Broadcast System ─────────────────────────────────────────────────────

class EmergencyBroadcaster:
    """
    Broadcasts emergency alerts via BOTH SMS and Voice Call simultaneously.
    Voice calls are the primary delivery method — they bypass SMS carrier
    blocking and are impossible to miss.
    """

    ALERT_TYPES = {
        "CRITICAL":   "CRITICAL ALERT",
        "WARNING":    "WARNING",
        "INFO":       "INFO ALERT",
        "DRILL":      "DRILL TEST",
        "EVACUATION": "EVACUATION ORDER",
        "ALL_CLEAR":  "ALL CLEAR",
    }

    VOICE_TEMPLATES = {
        "CRITICAL":   "This is a critical emergency alert. {message}. Please respond immediately.",
        "WARNING":    "This is an emergency warning. {message}. Please take action now.",
        "INFO":       "This is an emergency information alert. {message}.",
        "DRILL":      "This is a drill test alert. {message}. This is only a drill.",
        "EVACUATION": "This is an evacuation order. {message}. Evacuate immediately.",
        "ALL_CLEAR":  "All clear. {message}. The situation has been resolved.",
    }

    def __init__(self):
        self.account_sid = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
        self.auth_token  = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
        self.from_number = os.getenv("TWILIO_FROM_NUMBER", "").strip()

        if not all([self.account_sid, self.auth_token, self.from_number]):
            raise EnvironmentError(
                "\n\nMissing Twilio credentials!\n"
                "Add these to your .env file:\n"
                "  TWILIO_ACCOUNT_SID=ACxxxxxxxx\n"
                "  TWILIO_AUTH_TOKEN=your_token\n"
                "  TWILIO_FROM_NUMBER=+15674595278\n"
            )

        self.client    = Client(self.account_sid, self.auth_token)
        self.encryptor = MessageEncryptor()
        self.recipients: List[Recipient] = []
        logger.info("Emergency Broadcaster ready ✅  (SMS + Voice Calls)")

    # ── Recipient Management ───────────────────────────────────────────────────

    def add_recipient(self, name: str, phone: str, role: str = "responder"):
        r = Recipient(name=name, phone=phone, role=role)
        self.recipients.append(r)
        logger.info(f"Added: {name} ({role}) → {phone}")

    def load_recipients_from_file(self, path: str = "recipients.json"):
        try:
            with open(path) as f:
                data = json.load(f)
            items = data if isinstance(data, list) else data.get("recipients", [])
            for r in items:
                self.add_recipient(r["name"], r["phone"], r.get("role", "responder"))
            logger.info(f"Loaded {len(items)} recipients from {path}")
        except FileNotFoundError:
            logger.warning(f"{path} not found — skipping")

    def get_active_recipients(self, role_filter: Optional[str] = None) -> List[Recipient]:
        recipients = [r for r in self.recipients if r.active]
        if role_filter and role_filter.lower() != "all":
            recipients = [r for r in recipients if r.role == role_filter.lower()]
        return recipients

    # ── Message Builders ───────────────────────────────────────────────────────

    def build_sms(self, alert_type: str, body: str, incident_id: str) -> str:
        header = self.ALERT_TYPES.get(alert_type.upper(), "ALERT")
        ts = datetime.now(timezone.utc).strftime("%d-%m-%Y %H:%M UTC")
        ref = hashlib.md5(body.encode()).hexdigest()[:6].upper()
        msg = f"[{header}] {body} | ID:{incident_id} | {ts} | Ref:{ref}"
        return msg[:160] if len(msg) > 160 else msg

    def build_voice_twiml(self, alert_type: str, body: str, incident_id: str) -> str:
        template = self.VOICE_TEMPLATES.get(
            alert_type.upper(), "Emergency alert. {message}."
        )
        spoken = template.format(message=body)
        # Repeat message twice so recipient doesn't miss it
        full_speech = f"{spoken} I repeat. {spoken} Incident ID: {incident_id}."

        response = VoiceResponse()
        response.pause(length=1)
        response.say(full_speech, voice="alice", language="en-IN")
        response.pause(length=1)
        return str(response)

    # ── SMS Sender ─────────────────────────────────────────────────────────────

    def _send_sms(self, recipient: Recipient, message: str) -> tuple:
        try:
            msg = self.client.messages.create(
                body=message,
                from_=self.from_number,
                to=recipient.phone
            )
            logger.info(f"📱 SMS ✅  {recipient.name} ({recipient.phone}) SID:{msg.sid}")
            return "sent", msg.sid
        except TwilioRestException as e:
            logger.error(f"📱 SMS ❌  {recipient.name}: {e.msg}")
            return "failed", str(e.msg)

    # ── Voice Caller ───────────────────────────────────────────────────────────

    def _make_call(self, recipient: Recipient, twiml: str) -> tuple:
        try:
            call = self.client.calls.create(
                twiml=twiml,
                to=recipient.phone,
                from_=self.from_number
            )
            logger.info(f"📞 Call ✅  {recipient.name} ({recipient.phone}) SID:{call.sid}")
            return "initiated", call.sid
        except TwilioRestException as e:
            logger.error(f"📞 Call ❌  {recipient.name}: {e.msg}")
            return "failed", str(e.msg)

    # ── Per-recipient worker ───────────────────────────────────────────────────

    def _alert_recipient(
        self,
        recipient: Recipient,
        sms_text: str,
        twiml: str,
        results: list,
        lock: threading.Lock,
        send_sms: bool,
        make_call: bool,
    ):
        sms_status, sms_sid, sms_err   = "skipped", None, None
        call_status, call_sid, call_err = "skipped", None, None

        if send_sms:
            status, val = self._send_sms(recipient, sms_text)
            if status == "sent":
                sms_status, sms_sid = "sent", val
            else:
                sms_status, sms_err = "failed", val

        if make_call:
            status, val = self._make_call(recipient, twiml)
            if status == "initiated":
                call_status, call_sid = "initiated", val
            else:
                call_status, call_err = "failed", val

        result = AlertResult(
            recipient=recipient,
            sms_status=sms_status,
            call_status=call_status,
            sms_sid=sms_sid,
            call_sid=call_sid,
            sms_error=sms_err,
            call_error=call_err,
        )
        with lock:
            results.append(result)

    # ── Broadcast ──────────────────────────────────────────────────────────────

    def broadcast(
        self,
        alert_type: str,
        message_body: str,
        incident_id: Optional[str] = None,
        role_filter: Optional[str] = None,
        send_sms: bool = True,
        make_call: bool = True,
        max_threads: int = 10,
    ) -> Optional[BroadcastReport]:
        """
        Broadcast an emergency alert via SMS + Voice Call simultaneously.

        Args:
            alert_type:    CRITICAL | WARNING | INFO | DRILL | EVACUATION | ALL_CLEAR
            message_body:  The alert message text
            incident_id:   Optional — auto-generated if not provided
            role_filter:   Only send to this role (None = all)
            send_sms:      Send SMS (default True)
            make_call:     Make voice calls (default True)
            max_threads:   Max concurrent threads
        """
        if not incident_id:
            incident_id = f"INC-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"

        recipients = self.get_active_recipients(role_filter)
        if not recipients:
            logger.warning("No active recipients found.")
            return None

        sms_text = self.build_sms(alert_type, message_body, incident_id)
        twiml    = self.build_voice_twiml(alert_type, message_body, incident_id)

        encrypted = self.encryptor.encrypt(message_body)
        logger.info(f"📦 Encrypted audit: {encrypted[:40]}...")

        modes = []
        if send_sms:  modes.append("SMS")
        if make_call: modes.append("Voice Call")

        logger.info(f"\n{'='*55}")
        logger.info(f"🚨 BROADCASTING : {alert_type.upper()} | {incident_id}")
        logger.info(f"📨 Recipients   : {len(recipients)}")
        logger.info(f"📡 Channels     : {' + '.join(modes)}")
        logger.info(f"📝 Message      : {message_body}")
        logger.info(f"{'='*55}\n")

        results = []
        lock = threading.Lock()
        threads = []
        started_at = datetime.now(timezone.utc).isoformat()
        t0 = time.time()

        for recipient in recipients:
            t = threading.Thread(
                target=self._alert_recipient,
                args=(recipient, sms_text, twiml, results, lock, send_sms, make_call)
            )
            threads.append(t)
            t.start()
            if len(threads) % max_threads == 0:
                for bt in threads[-max_threads:]:
                    bt.join()

        for t in threads:
            t.join()

        duration = round(time.time() - t0, 2)
        completed_at = datetime.now(timezone.utc).isoformat()

        sms_sent        = sum(1 for r in results if r.sms_status == "sent")
        sms_failed      = sum(1 for r in results if r.sms_status == "failed")
        calls_initiated = sum(1 for r in results if r.call_status == "initiated")
        calls_failed    = sum(1 for r in results if r.call_status == "failed")

        report = BroadcastReport(
            incident_id=incident_id,
            alert_type=alert_type,
            message=message_body,
            total=len(recipients),
            sms_sent=sms_sent,
            sms_failed=sms_failed,
            calls_initiated=calls_initiated,
            calls_failed=calls_failed,
            results=results,
            started_at=started_at,
            completed_at=completed_at,
            duration_seconds=duration,
        )

        self._print_report(report)
        self._save_report(report)
        return report

    # ── Reporting ──────────────────────────────────────────────────────────────

    def _print_report(self, report: BroadcastReport):
        logger.info(f"\n{'='*55}")
        logger.info(f"📊 BROADCAST REPORT — {report.incident_id}")
        logger.info(f"   Total            : {report.total}")
        logger.info(f"   📱 SMS sent      : {report.sms_sent}")
        logger.info(f"   📱 SMS failed    : {report.sms_failed}")
        logger.info(f"   📞 Calls started : {report.calls_initiated}")
        logger.info(f"   📞 Calls failed  : {report.calls_failed}")
        logger.info(f"   ⏱  Duration      : {report.duration_seconds}s")
        logger.info(f"{'='*55}\n")

    def _save_report(self, report: BroadcastReport):
        filename = f"report_{report.incident_id}.json"
        with open(filename, "w") as f:
            json.dump({
                "incident_id":      report.incident_id,
                "alert_type":       report.alert_type,
                "message":          report.message,
                "total":            report.total,
                "sms_sent":         report.sms_sent,
                "sms_failed":       report.sms_failed,
                "calls_initiated":  report.calls_initiated,
                "calls_failed":     report.calls_failed,
                "duration_seconds": report.duration_seconds,
                "started_at":       report.started_at,
                "completed_at":     report.completed_at,
                "results": [
                    {
                        "name":         r.recipient.name,
                        "phone":        r.recipient.phone,
                        "role":         r.recipient.role,
                        "sms_status":   r.sms_status,
                        "call_status":  r.call_status,
                        "sms_sid":      r.sms_sid,
                        "call_sid":     r.call_sid,
                        "sms_error":    r.sms_error,
                        "call_error":   r.call_error,
                        "timestamp":    r.timestamp,
                    }
                    for r in report.results
                ],
            }, f, indent=2)
        logger.info(f"📁 Report saved: {filename}")


# ─── Entry Point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    broadcaster = EmergencyBroadcaster()

    # ── Add your verified recipients ──────────────────────────────────────────
    broadcaster.add_recipient("Control Room", "+917358638407", role="admin")

    # Or load from file:
    # broadcaster.load_recipients_from_file("recipients.json")

    # ── Broadcast via SMS + Voice Call ────────────────────────────────────────
    report = broadcaster.broadcast(
        alert_type="CRITICAL",
        message_body=(
            "Gas leak detected at Sector 7 Industrial Zone. "
            "Evacuate immediately. Avoid open flames. "
            "Report to the designated assembly point."
        ),
        incident_id="INC-20260426-001",
        send_sms=True,    # ← set False to skip SMS
        make_call=True,   # ← set False to skip voice calls
    )