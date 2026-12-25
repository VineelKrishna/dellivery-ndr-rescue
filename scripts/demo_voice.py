"""Preview a synthetic missed-delivery call or explicitly call your own approved number."""
import argparse
import os
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent import Agent
from app.config import settings
from app.store import Store
from app.voice import IST, PROMPTS, TwilioCalls, VoiceConfig, twiml


DEMO_END_HOUR = 23


class PreviewCalls:
    def check_script(self, language):
        return True

    def place(self, number, language):
        return "local-preview", "queued"

    def status(self, sid):
        return "completed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", choices=list(PROMPTS), default="en")
    parser.add_argument("--call-my-number", action="store_true",
                        help="Place one real, potentially billable call to your own approved number")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--automatic", action="store_true",
                      help="Run the no-reply scheduler on one synthetic shipment. Offline unless --call-my-number.")
    mode.add_argument("--check-worker", action="store_true",
                      help="Check all public language routes without contacting Twilio or placing a call")
    mode.add_argument("--trial-template", action="store_true",
                      help="Use Twilio's hosted trial text-to-speech sample for a single self-test")
    mode.add_argument("--print-twiml", action="store_true",
                      help="Print the delivery script as TwiML and exit without calling")
    mode.add_argument("--twiml-url", "--twiml-bin", action="store_true",
                      help="Check TWILIO_DEMO_TWIML_URL offline, or use it with --call-my-number")
    args = parser.parse_args()
    worker_url = os.getenv("TWILIO_VOICE_URL", "").strip()
    if args.check_worker:
        if args.call_my_number or not worker_url:
            parser.error("--check-worker needs TWILIO_VOICE_URL and cannot be combined with --call-my-number.")
        try:
            client = TwilioCalls(VoiceConfig("", "", "", frozenset(), worker_url=worker_url))
        except ValueError as exc:
            parser.error(str(exc))
        success = True
        for language in PROMPTS:
            for method in ("GET", "POST"):
                ok = client.check_script(language, method)
                print(language, method, "matches" if ok else "missing, unreachable or unexpected XML")
                success = success and ok
        return 0 if success else 1
    if args.print_twiml:
        if args.call_my_number:
            parser.error("--print-twiml cannot be combined with --call-my-number.")
        print(twiml(args.language))
        return 0
    hosted_url = ""
    if args.twiml_url:
        hosted_url = os.getenv("TWILIO_DEMO_TWIML_URL", "").strip()
        if not hosted_url:
            parser.error("Set TWILIO_DEMO_TWIML_URL in .env to your own TwiML endpoint.")
        if args.language != "en" and hosted_url.startswith("https://handler.twilio.com/"):
            parser.error("Only Workers support language-specific routes. Omit --language for a Bin.")
    if args.trial_template and (not args.call_my_number or args.language != "en"):
        parser.error("--trial-template requires --call-my-number and the default English language.")
    if args.call_my_number:
        if settings.voice:
            parser.error("Set VOICE_ENABLED=false before running an isolated test call.")
        try:
            if args.automatic and not worker_url:
                parser.error("Set TWILIO_VOICE_URL to your Worker /voice endpoint first.")
            # The personal scheduler test uses the same minimal form as the hosted English demo.
            config = replace(VoiceConfig.provider_settings(), delay=2, end_hour=DEMO_END_HOUR,
                             demo=True, worker_url=worker_url if args.automatic else "",
                             trial_template=args.trial_template, demo_twiml_url=hosted_url)
        except ValueError as exc:
            parser.error(str(exc))
        if len(config.consented) != 1:
            parser.error("Use only your own mobile number in VOICE_CONSENTED_NUMBERS for the demo.")
        if not 10 <= datetime.now(IST).hour < config.end_hour:
            parser.error(f"The live demo is available from 10:00 until {config.end_hour}:00 IST.")
        print("Live self-test with a synthetic shipment. One Twilio call may be billed.", flush=True)
    else:
        config = VoiceConfig("", "", "", frozenset({"+919999999999"}), 2)
        if args.twiml_url:
            try:
                config = replace(config, demo=True, demo_twiml_url=hosted_url)
            except ValueError as exc:
                parser.error(str(exc))
            form = TwilioCalls(config).call_form(next(iter(config.consented)), args.language)
            print("TwiML URL format valid. Offline request fields:", ", ".join(sorted(form)))
            print("Hosted content and trial acceptance have not been checked.")
            return 0
        print("Offline preview. All call statuses are simulated. No telephone call is made.")
    if args.twiml_url:
        print("Using your hosted TwiML instructions.")
    else:
        print("Using Twilio's trial speech sample." if args.trial_template else PROMPTS[args.language][1])
    with tempfile.TemporaryDirectory() as folder:
        store = Store(str(Path(folder) / "preview.sqlite3"))
        shipment = {"awb": "DEMO", "reason_code": "CUSTOMER_NOT_REACHABLE",
                    "phone": next(iter(config.consented)), "preferred_language": args.language}
        fixture = SimpleNamespace(get_case=lambda awb, open_only: shipment)
        agent = Agent(store, lambda cid: fixture, SimpleNamespace(voice=config, reminder_after_seconds=1))
        if not args.call_my_number:
            agent.voice.client = PreviewCalls()
        cid, _ = agent.start(store.upsert_shipment(shipment))
        if args.automatic:
            print("Waiting for the synthetic customer's reply deadline.", flush=True)
            time.sleep(1.1)
            if agent.send_due_reminders() != 1:
                parser.error("No reminder was due. No call submitted.")
        else:
            due = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
            agent.send_reminder(store.update_conversation(cid, reminder_due_at=due))
        jobs = store.voice_jobs("", disabled=True)
        if len(jobs) != 1 or jobs[0]["conversation_id"] != cid:
            parser.error("Expected a single eligible demo job. No call submitted.")
        job = jobs[0]
        scheduled = datetime.fromisoformat(job["due_at"])
        if args.call_my_number and (scheduled - datetime.now(timezone.utc)).total_seconds() > 5:
            parser.error("The calling window has ended.")
        print("One chat reminder sent in the demo. Waiting for the voice fallback.", flush=True)
        for i in range(50):
            if args.call_my_number:
                time.sleep(3)
            agent.voice.tick(None if args.call_my_number else scheduled + timedelta(seconds=i))
            events = [e for e in store.list_events("DEMO") if e["kind"] == "voice_call_finished"]
            if events:
                details = events[-1]["details"]
                status = details["status"]
                print("Call outcome", status)
                if status == "script_unavailable":
                    print("No call submitted. Check the deployed language routes with --check-worker.")
                if status == "rejected":
                    print("Twilio HTTP status", details.get("http_status", "unavailable"))
                    if "reason" in details:
                        print("Check", details["reason"])
                    if "code" in details:
                        print("Twilio error", details["code"])
                        print("https://www.twilio.com/docs/api/errors/" + details["code"])
                    else:
                        print("No Twilio code returned. Check the Twilio Console Voice logs.")
                return 0 if status == "completed" else 1
        print("Status unavailable. Check the Twilio call log before considering another attempt.")
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
