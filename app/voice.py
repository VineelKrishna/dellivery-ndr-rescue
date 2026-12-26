"""One outbound delivery reminder per eligible conversation, with no automatic redial."""
import base64
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree as ET

from app.incidents import attempt_identity


IST = timezone(timedelta(hours=5, minutes=30))
TERMINAL = {"completed", "busy", "failed", "no-answer", "canceled"}
LIVE = {"queued", "initiated", "ringing", "in-progress"}
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
WORKER_URL = re.compile(rf"https://{DNS_LABEL}\.{DNS_LABEL}\.workers\.dev/voice")
PROMPTS = {
    "en": ("en-IN", "Hello. This is an automated call from Dellivery. Please reply in your delivery chat to arrange delivery. To stop automated contact, type STOP in the chat. Thank you."),
    "hi": ("hi-IN", "नमस्ते। यह डेलिवरी की स्वचालित कॉल है। डिलीवरी के लिए कृपया हमारी चैट में जवाब दें। स्वचालित संपर्क रोकने के लिए चैट में अंग्रेज़ी में स्टॉप लिखें। धन्यवाद।"),
    "hinglish": ("hi-IN", "नमस्ते। ये डेलिवरी की ऑटोमेटेड कॉल है। डिलीवरी के लिए प्लीज़ चैट में रिप्लाई करें। ऑटोमेटेड कॉल और मैसेज बंद करने के लिए चैट में इंग्लिश में स्टॉप लिखें। थैंक यू।"),
    "ta": ("ta-IN", "வணக்கம். இது டெல்லிவரியின் தானியங்கி அழைப்பு. விநியோகத்தை ஏற்பாடு செய்ய எங்கள் அரட்டையில் பதிலளிக்கவும். தானியங்கி தொடர்பை நிறுத்த அரட்டையில் ஆங்கிலத்தில் ஸ்டாப் என்று எழுதவும். நன்றி."),
}


def twiml(language):
    locale, message = PROMPTS.get(language, PROMPTS["en"])
    root = ET.Element("Response")
    ET.SubElement(root, "Say", language=locale).text = message
    ET.SubElement(root, "Hangup")
    return ET.tostring(root, encoding="unicode")


def destination(phone):
    number = re.sub(r"[\s()-]", "", str(phone))
    if re.fullmatch(r"[6-9][0-9]{9}", number):
        number = "+91" + number
    return number if re.fullmatch(r"\+91[6-9][0-9]{9}", number) else ""


def calling_time(when, end_hour=18):
    local = when.astimezone(IST)
    if local.hour >= end_hour:
        local += timedelta(days=1)
    if not 10 <= local.hour < end_hour:
        local = local.replace(hour=10, minute=0, second=0, microsecond=0)
    return local.astimezone(timezone.utc)


@dataclass(frozen=True)
class VoiceConfig:
    account: str = field(repr=False)
    token: str = field(repr=False)
    caller: str = field(repr=False)
    consented: frozenset[str] = field(repr=False)
    delay: int = 3600
    end_hour: int = 18
    demo: bool = False
    trial_template: bool = False
    demo_twiml_url: str = field(default="", repr=False)
    worker_url: str = field(default="", repr=False)

    def __post_init__(self):
        if self.worker_url:
            if self.trial_template or self.demo_twiml_url or not WORKER_URL.fullmatch(self.worker_url):
                raise ValueError("TWILIO_VOICE_URL must be the HTTPS /voice endpoint of your own workers.dev Worker.")
        if self.demo_twiml_url:
            if not self.demo or self.trial_template:
                raise ValueError("Hosted TwiML is only available for a separate demo.")
            # Twilio sends call metadata to this endpoint. Restrict the accepted URL shapes.
            twilio_bin = r"https://handler\.twilio\.com/twiml/EH[0-9a-fA-F]{32}"
            if not WORKER_URL.fullmatch(self.demo_twiml_url) and not re.fullmatch(twilio_bin, self.demo_twiml_url):
                raise ValueError("TWILIO_DEMO_TWIML_URL must be your HTTPS workers.dev /voice URL or TwiML Bin URL.")

    def script_url(self, language):
        base = self.worker_url or self.demo_twiml_url
        if not base or language == "en":
            return base
        if language not in PROMPTS or not WORKER_URL.fullmatch(base):
            raise ValueError("A supported Worker language is required for this script.")
        return base + "/" + language

    @classmethod
    def from_env(cls):
        if os.getenv("VOICE_ENABLED", "").lower() not in {"1", "true", "yes", "on"}:
            return None
        return cls.provider_settings(worker_url=os.getenv("TWILIO_VOICE_URL", "").strip())

    @classmethod
    def provider_settings(cls, *, worker_url=""):
        account = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
        token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
        caller = os.getenv("TWILIO_FROM_NUMBER", "").strip()
        numbers = frozenset(destination(n) for n in os.getenv("VOICE_CONSENTED_NUMBERS", "").split(","))
        if not re.fullmatch(r"AC[0-9a-fA-F]{32}", account) or not token:
            raise ValueError("Voice requires a Twilio account SID and auth token")
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", caller) or caller.startswith("+91"):
            raise ValueError("Set TWILIO_FROM_NUMBER to an international non-Indian caller ID")
        if "" in numbers:
            raise ValueError("Set VOICE_CONSENTED_NUMBERS to approved Indian mobile numbers")
        return cls(account, token, caller, numbers, max(1, int(os.getenv("VOICE_DELAY_SECONDS", "3600"))),
                   worker_url=worker_url)


class VoiceError(Exception):
    """Keep Twilio's numeric codes without its potentially sensitive error body."""

    def __init__(self, category, http_status=None, code=None, reason=None):
        super().__init__(category)
        self.http_status = http_status
        self.code = code if re.fullmatch(r"[0-9]{4,6}", str(code)) else None
        self.reason = reason

    @classmethod
    def rejection(cls, response):
        try:
            raw = response.read(65536).decode("utf-8", "replace")
        except Exception:
            raw = ""
        try:
            data = json.loads(raw)
        except ValueError:
            data = {"message": raw}
        if not isinstance(data, dict):
            data = {}
        nested = data.get("error")
        if isinstance(nested, dict):
            data = {**data, **nested}
        code = data.get("code") or data.get("error_code")
        # Trial endpoints sometimes return a message instead of a numeric Twilio code.
        # Never surface the raw response, which can include customer identifiers.
        message = " ".join(str(data.get(k, "")) for k in ("message", "detail", "error")).lower()
        topics = (
            ("recipient verification", ("unverified", "not verified", "verified recipient")),
            ("caller number", ("from number", "from phone", "caller id", "from is required")),
            ("destination permissions", ("geo permission", "geographic", "international permissions")),
            ("trial quota", ("quota", "trial balance", "insufficient funds", "trial expired")),
            ("voice instructions", ("twiml", "template", "webhook", "url is required")),
            ("trial account restrictions", ("trial", "upgrade your account")),
        )
        reason = next((name for name, terms in topics if any(t in message for t in terms)), None)
        return cls("rejected", response.status, code, reason)


class TwilioCalls:
    def __init__(self, config):
        self.config = config

    def check_script(self, language, method="POST"):
        """Verify the public Worker with no credentials, customer data or redirects."""
        if not (self.config.worker_url or WORKER_URL.fullmatch(self.config.demo_twiml_url)):
            return True
        try:
            endpoint = urlsplit(self.config.script_url(language))
            connection = HTTPSConnection(endpoint.hostname, timeout=5)
            try:
                connection.request(method, endpoint.path, headers={"Content-Type": "application/x-www-form-urlencoded"})
                response = connection.getresponse()
                if response.status != 200 or response.getheader("Content-Type", "").split(";")[0] not in (
                        "application/xml", "text/xml"):
                    return False
                # The deployed Worker must return exactly the fixed, reviewed instructions.
                return response.read(4097).strip() == twiml(language).encode("utf-8")
            finally:
                connection.close()
        except Exception:
            return False

    def _request(self, sid="", form=None):
        config = self.config
        auth = base64.b64encode(f"{config.account}:{config.token}".encode()).decode()
        path = f"/2010-04-01/Accounts/{config.account}/Calls" + (f"/{sid}" if sid else "") + ".json"
        headers = {"Authorization": "Basic " + auth}
        body = None
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = urlencode(form)
        connection = HTTPSConnection("api.twilio.com", timeout=6)
        try:
            connection.request("POST" if form is not None else "GET", path, body, headers)
            response = connection.getresponse()
            if 400 <= response.status < 500:
                raise VoiceError.rejection(response)
            if response.status not in (200, 201):
                raise VoiceError("unknown")
            data = json.loads(response.read(65536))
            if not isinstance(data, dict) or not re.fullmatch(r"CA[0-9a-fA-F]{32}", str(data.get("sid"))):
                raise VoiceError("unknown")
            if sid and sid != data["sid"]:
                raise VoiceError("unknown")
            if data.get("status") not in LIVE | TERMINAL:
                raise VoiceError("unknown")
            return data["sid"], data["status"]
        except VoiceError:
            raise
        except Exception:
            raise VoiceError("unknown") from None
        finally:
            connection.close()

    def call_form(self, number, language):
        form = {"To": number, "From": self.config.caller}
        if self.config.worker_url or self.config.demo_twiml_url:
            form["Url"] = self.config.script_url(language)
        elif self.config.demo and self.config.trial_template:
            form["Url"] = "https://webhooks.twilio.com/v1/Voice/Template/voice_text_to_speech"
        else:
            form["Twiml"] = twiml(language)
        if not self.config.demo:
            form.update(Timeout=25, TimeLimit=60, Record="false")
        return form

    def place(self, number, language):
        return self._request(form=self.call_form(number, language))

    def status(self, sid):
        return self._request(sid)[1]

    def cancel(self, sid, status):
        return self._request(sid, {"Status": "completed" if status == "in-progress" else "canceled"})[1]


class VoiceFallback:
    def __init__(self, store, config, tms_factory):
        self.tms_factory = tms_factory
        self.store = store
        self.config = config
        self.client = TwilioCalls(config) if config else None

    def _number(self, awb):
        if not self.config:
            return ""
        shipment = self.store.get_shipment(awb)
        number = destination(shipment["phone"])
        if not number or number not in self.config.consented:
            return ""
        if any(destination(other) == number for other in self.store.opted_out_phones()):
            return ""
        if json.loads(shipment["raw_json"]).get("opted_out"):
            return ""
        if shipment["status"].lower().startswith(("delivered", "rto", "cancel", "return")):
            return ""
        return number

    def plan(self, awb, now):
        number = self._number(awb)
        if not number:
            return None
        due = calling_time(now + timedelta(seconds=self.config.delay), self.config.end_hour)
        return hashlib.sha256(number.encode()).hexdigest(), due.isoformat(timespec="seconds")

    def tick(self, now=None):
        clock = now or datetime.now(timezone.utc)
        jobs = self.store.voice_jobs(clock.isoformat(timespec="seconds"), disabled=not self.config)
        checked = False
        for job in jobs:
            # A rate-limited network read must not block STOP or takeover.
            check = None
            if job["phase"] == "scheduled" and self.config and self.store.voice_eligible(job["conversation_id"]):
                if checked:
                    continue  # Limit new calls per tick and prioritize existing call status checks.
                checked = True
                check = self._check_open_case(job)
                if check == "verified" and (self.config.worker_url or self.config.demo_twiml_url):
                    language = self.store.get_conversation(job["conversation_id"])["language"]
                    if not self.client.check_script(language):
                        check = "script_unavailable"
            with self.store.guard(job["awb"]):
                self._process(job, now or datetime.now(timezone.utc), check)

    def _check_open_case(self, job):
        try:
            current = self.tms_factory(job["conversation_id"]).get_case(job["awb"], open_only=True)
            if not current or current.get("opted_out") or current.get("awb") != job["awb"]:
                return "canceled"
            if str(current.get("status", "")).lower().startswith(("delivered", "rto", "cancel", "return")):
                return "canceled"
            # The next delivery may already have failed between two NDR polls.
            saved = json.loads(self.store.get_shipment(job["awb"])["raw_json"])
            identity = attempt_identity(saved)
            if identity and identity != attempt_identity(current):
                return "canceled"
            phone = current.get("phone") or (current.get("customer") or {}).get("phone")
            if not phone or destination(phone) != self._number(job["awb"]):
                return "number_changed"
            return "verified"
        except Exception:
            return "tms_unavailable"

    def _process(self, job, now, check):
        cid = job["conversation_id"]
        stamp = now.isoformat(timespec="seconds")

        def finish(outcome):
            self.store.finish_voice(job, outcome, stamp)

        if job["phase"] == "dispatching":
            # A crash after submission might have lost the provider ID. Never dial again.
            return finish("unknown")
        number = self._number(job["awb"])
        eligible = (bool(number) and hashlib.sha256(number.encode()).hexdigest() == job["destination_ref"]
                    and self.store.voice_eligible(cid))
        if job["phase"] == "tracking":
            if not self.client:
                return finish("unknown")
            if now - datetime.fromisoformat(job["started_at"]) > timedelta(minutes=5):
                return finish("unknown")
            try:
                status = self.client.status(job["provider_id"])
                if status in LIVE and not eligible:
                    status = self.client.cancel(job["provider_id"], status)
            except VoiceError:
                return  # Only recheck the existing call, never repeat the create request.
            if status in TERMINAL:
                finish(status)
            else:
                self.store.voice_progress(job, status, stamp)
            return
        if not eligible:
            return finish("canceled")
        if check != "verified":
            return finish(check or "canceled")
        if (now - datetime.fromisoformat(job["due_at"]) > timedelta(hours=1)
                or calling_time(now, self.config.end_hour) != now):
            return finish("expired")
        cutoff = (now - timedelta(days=1)).isoformat(timespec="seconds")
        if not self.store.claim_voice(job, stamp, cutoff):
            return finish("suppressed")
        job["phase"] = "dispatching"
        language = self.store.get_conversation(cid)["language"]
        try:
            sid, status = self.client.place(number, language)
        except VoiceError as exc:
            if str(exc) == "rejected":
                return self.store.finish_voice(job, "rejected", stamp, http_status=exc.http_status,
                                               code=exc.code, reason=exc.reason)
            return finish("unknown")
        if status in TERMINAL:
            return finish(status)
        self.store.track_voice(job, sid, status, stamp)

    def run(self, stop):
        while not stop.wait(3):
            try:
                self.tick()
                if not self.config and not self.store.voice_jobs("", disabled=True):
                    return
            except Exception:
                logging.getLogger("dellivery").warning({"event": "voice_worker_error"})
