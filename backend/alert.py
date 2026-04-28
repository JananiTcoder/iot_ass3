"""
alert.py — Area-based SMS alert system using Twilio.
Each area gets its own message sent to its contact list.
"""
from twilio.rest import Client
import os

# ── CONFIG — fill these from Twilio console ──────────────────
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "YOUR_ACCOUNT_SID")
TWILIO_AUTH_TOKEN  = os.getenv("TWILIO_AUTH_TOKEN",  "YOUR_AUTH_TOKEN")
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM",        "+1XXXXXXXXXX")
# ─────────────────────────────────────────────────────────────

def send_area_alerts(message: str, numbers: list) -> bool:
    """
    Send SMS to all numbers in the given area list.
    Returns True if at least one SMS was sent successfully.
    """
    if not numbers:
        return False
    if TWILIO_ACCOUNT_SID == "YOUR_ACCOUNT_SID":
        print(f"⚠️  Twilio not configured — would send to: {numbers}")
        print(f"   Message: {message[:80]}...")
        return False  # Simulation mode
    try:
        client  = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        success = False
        for number in numbers:
            try:
                client.messages.create(body=message, from_=TWILIO_FROM_NUMBER, to=number)
                print(f"  ✅ SMS → {number}")
                success = True
            except Exception as e:
                print(f"  ❌ SMS FAILED → {number}: {e}")
        return success
    except Exception as e:
        print(f"❌ Twilio client error: {e}")
        return False
