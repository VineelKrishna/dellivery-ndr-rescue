import json
import os
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs
from xml.etree import ElementTree as ET

from app.agent import Agent
from app.store import Store
from app.tms import TMSClient, TMSUnavailable
from app.voice import IST, TwilioCalls, VoiceConfig, VoiceFallback, calling_time, twiml


NUMBER = "+919999999999"
SID = "CA" + "a" * 32
CONFIG = VoiceConfig("AC" + "b" * 32, "fake-test-token", "+12025550123", frozenset({NUMBER}), 60)
WORKER = "https://voice.example.workers.dev/voice"


class VoiceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(str(Path(folder.name) / "voice.sqlite3"))
        self.tms = Mock()
        self.tms.get_case.side_effect = lambda awb, **kw: {"awb": awb, "customer": {"phone": NUMBER}}
        self.tms.write_action.return_value = {"ok": True}
        settings = SimpleNamespace(voice=CONFIG, reminder_after_seconds=10, llm_base_url="")
        self.agent = Agent(self.store, lambda cid: self.tms, settings)
        self.worker = self.agent.voice
        # Patch the transport for every test, including failure paths.
        mock_http = patch("app.voice.HTTPSConnection")
        self.http = mock_http.start()
        self.addCleanup(mock_http.stop)
        self.connection = self.http.return_value
        self.response = self.connection.getresponse.return_value
        self.respond("queued")

    def respond(self, status):
        self.response.status = 201 if status == "queued" else 200
        self.response.read.return_value = json.dumps({"sid": SID, "status": status}).encode()

    def start(self, awb="TEST", phone=NUMBER):
        shipment = self.store.upsert_shipment({"awb": awb, "phone": phone, "language": "ta",
                                               "reason_code": "CUSTOMER_NOT_REACHABLE"})
        cid, _ = self.agent.start(shipment)
        conversation = self.store.update_conversation(cid, reminder_due_at="2000-01-01T00:00:00+00:00")
        self.assertTrue(self.agent.send_reminder(conversation))
        self.assertFalse(self.agent.send_reminder(conversation))
        return cid

    def due(self, awb="TEST"):
        event = next(e for e in self.store.list_events(awb) if e["kind"] == "voice_call_scheduled")
        return datetime.fromisoformat(event["details"]["due_at"])

    def outcome(self, awb="TEST"):
        return [e["details"]["status"] for e in self.store.list_events(awb) if e["kind"] == "voice_call_finished"]

    def test_calls_off_by_default_and_invalid_config_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(VoiceConfig.from_env())
            os.environ["VOICE_ENABLED"] = "true"
            with self.assertRaises(ValueError):
                VoiceConfig.from_env()
            os.environ.update(TWILIO_ACCOUNT_SID=CONFIG.account, TWILIO_AUTH_TOKEN=CONFIG.token,
                              TWILIO_FROM_NUMBER=CONFIG.caller, VOICE_CONSENTED_NUMBERS="*")
            with self.assertRaises(ValueError):
                VoiceConfig.from_env()
            os.environ["VOICE_CONSENTED_NUMBERS"] = NUMBER
            self.assertEqual(CONFIG.consented, VoiceConfig.from_env().consented)

    def test_approved_call_form_polling_and_handoff(self):
        cid = self.start(phone=NUMBER[3:])
        due = self.due()
        self.worker.tick(due - timedelta(seconds=1))
        self.http.assert_not_called()
        self.worker.tick(due)
        self.tms.get_case.assert_called_once_with("TEST", open_only=True)
        self.http.assert_called_with("api.twilio.com", timeout=6)
        method, path, body, headers = self.connection.request.call_args.args
        self.assertEqual("POST", method)
        self.assertEqual("/2010-04-01/Accounts/" + CONFIG.account + "/Calls.json", path)
        self.assertTrue(headers["Authorization"].startswith("Basic "))
        form = parse_qs(body)
        self.assertEqual([NUMBER], form["To"])
        self.assertEqual(["false"], form["Record"])
        self.assertEqual([twiml("ta")], form["Twiml"])
        self.assertEqual([], self.outcome())
        self.respond("completed")
        restarted = VoiceFallback(Store(self.store.path), CONFIG, lambda cid: self.tms)
        restarted.tick(due + timedelta(seconds=5))
        restarted.tick(due + timedelta(seconds=10))
        self.assertEqual(["POST", "GET"], [c.args[0] for c in self.connection.request.call_args_list])
        self.assertEqual(["completed"], self.outcome())
        self.assertTrue(self.store.get_conversation(cid)["human_owned"])
        self.assertEqual(0, self.store.dashboard()["rescued_count"])
        events = json.dumps(self.store.list_events("TEST"))
        for private in (NUMBER[3:], CONFIG.token, SID, CONFIG.account):
            self.assertNotIn(private, events)

    def test_automatic_worker_urls_preflight_and_progress(self):
        with patch.dict(os.environ, {"VOICE_ENABLED": "true", "TWILIO_VOICE_URL": WORKER,
                                    "TWILIO_ACCOUNT_SID": CONFIG.account, "TWILIO_AUTH_TOKEN": CONFIG.token,
                                    "TWILIO_FROM_NUMBER": CONFIG.caller, "VOICE_CONSENTED_NUMBERS": NUMBER}):
            config = VoiceConfig.from_env()
        self.assertEqual(18, config.end_hour)
        client = TwilioCalls(config)
        for language in ("en", "hi", "hinglish", "ta"):
            form = client.call_form(NUMBER, language)
            self.assertEqual(WORKER + ("" if language == "en" else "/" + language), form["Url"])
            self.assertNotIn("Twiml", form)
            self.assertEqual((25, 60, "false"), (form["Timeout"], form["TimeLimit"], form["Record"]))
        self.assertEqual("", CONFIG.worker_url)
        for invalid in (WORKER.replace("https:", "http:"), WORKER + "?x=1", WORKER + "/hi",
                        WORKER.replace("workers.dev", "workers.dev.example.org")):
            with self.assertRaises(ValueError):
                replace(CONFIG, worker_url=invalid)

        hosted = Mock()
        hosted.getresponse.return_value.status = 200
        hosted.getresponse.return_value.getheader.return_value = "application/xml; charset=utf-8"
        hosted.getresponse.return_value.read.return_value = twiml("ta").encode()
        self.http.side_effect = lambda host, **kw: hosted if host == "voice.example.workers.dev" else self.connection
        self.worker = self.agent.voice = VoiceFallback(self.store, config, lambda cid: self.tms)
        cid = self.start()
        due = self.due()
        self.assertEqual({"scheduled": 1}, self.store.dashboard()["voice_counts"])
        self.worker.tick(due)
        hosted.request.assert_called_once_with("POST", "/voice/ta",
                                               headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual([WORKER + "/ta"], parse_qs(self.connection.request.call_args.args[2])["Url"])
        for i, state in enumerate(("ringing", "ringing", "in-progress", "completed"), 1):
            self.respond(state)
            self.worker.tick(due + timedelta(seconds=i * 3))
            self.assertEqual({state: 1}, self.store.dashboard()["voice_counts"])
            self.assertEqual(state, self.store.list_shipments(voice=state)["items"][0]["voice_status"])
        self.assertEqual(0, self.store.list_shipments(voice="no-answer")["total"])
        self.assertEqual(1, self.store.list_shipments(voice="any")["total"])
        self.assertTrue(self.store.get_conversation(cid)["human_owned"])
        events = self.store.list_events("TEST")
        self.assertEqual(["ringing", "in-progress"],
                         [e["details"]["status"] for e in events if e["kind"] == "voice_call_progress"])
        self.assertEqual(1, sum(c.args[0] == "POST" for c in self.connection.request.call_args_list))

    def test_wrong_script_stops_before_dial_and_hands_off(self):
        config = replace(CONFIG, worker_url=WORKER)
        self.worker = self.agent.voice = VoiceFallback(self.store, config, lambda cid: self.tms)
        self.response.status = 200
        self.response.getheader.return_value = "application/xml"
        self.response.read.return_value = twiml("en").encode()  # The shipment requires Tamil.
        cid = self.start()
        self.worker.tick(self.due())
        self.assertEqual(["script_unavailable"], self.outcome())
        self.assertTrue(self.store.get_conversation(cid)["human_owned"])
        self.http.assert_called_once_with("voice.example.workers.dev", timeout=5)
        self.assertNotIn("voice_call_attempted", [e["kind"] for e in self.store.list_events("TEST")])

    def test_status_migration_recovers_old_outcomes_without_redial(self):
        self.start()
        self.respond("no-answer")
        self.worker.tick(self.due())
        with sqlite3.connect(self.store.path) as db:
            db.execute("ALTER TABLE voice_calls DROP COLUMN call_status")
        db.close()
        reopened = Store(self.store.path)
        self.assertEqual({"no-answer": 1}, reopened.dashboard()["voice_counts"])
        self.assertEqual([], reopened.voice_jobs("", disabled=True))
        self.connection.request.assert_called_once()

    def test_automatic_self_test_uses_real_scheduler_and_minimal_demo_form(self):
        from scripts import demo_voice

        class Clock(datetime):
            current = datetime(2026, 12, 25, 22, 30, tzinfo=IST)

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz)

        def advance(seconds):
            Clock.current += timedelta(seconds=seconds)

        self.respond("completed")
        with patch.dict(os.environ, {"TWILIO_VOICE_URL": WORKER}), \
                patch.object(demo_voice, "settings", SimpleNamespace(voice=None)), \
                patch.object(VoiceConfig, "provider_settings", return_value=CONFIG), \
                patch.object(demo_voice, "datetime", Clock), patch("app.agent.datetime", Clock), \
                patch("app.voice.datetime", Clock), patch("time.sleep", advance), \
                patch.object(TwilioCalls, "check_script", return_value=True) as check, \
                patch("sys.argv", ["demo_voice.py", "--automatic", "--call-my-number", "--language", "hi"]), \
                patch("builtins.print"):
            self.assertEqual(0, demo_voice.main())
        self.connection.request.assert_called_once()
        check.assert_called_once_with("hi")
        form = parse_qs(self.connection.request.call_args.args[2])
        self.assertEqual([WORKER + "/hi"], form["Url"])
        self.assertEqual([NUMBER], form["To"])
        self.assertEqual({"From", "To", "Url"}, set(form))
        self.assertEqual([CONFIG.caller], form["From"])
        self.assertEqual(0, self.store.list_shipments()["total"])

    def test_unapproved_number_uses_existing_handoff(self):
        cid = self.start(phone="8888888888")
        self.assertTrue(self.store.get_conversation(cid)["human_owned"])
        self.assertEqual([], self.store.voice_jobs("", disabled=True))
        self.http.assert_not_called()

    def test_reply_stop_and_takeover_prevent_scheduled_calls(self):
        for value in ("hello", "takeover", "STOP"):
            cid = self.start(awb=value)
            if value == "takeover":
                self.store.update_conversation(cid, human_owned=True, status="needs_action")
                self.store.update_conversation(cid, human_owned=False, status="pending")
            else:
                self.agent.process(cid, value)
            self.worker.tick(self.due(value))
            self.assertEqual(["canceled"], self.outcome(value))
        self.http.assert_not_called()
        self.tms.get_case.assert_not_called()

    def test_stop_while_ringing_requests_cancellation(self):
        cid = self.start()
        due = self.due()
        self.worker.tick(due)
        self.agent.process(cid, "STOP")
        self.response.read.side_effect = [json.dumps({"sid": SID, "status": status}).encode()
                                          for status in ("ringing", "canceled")]
        self.worker.tick(due + timedelta(seconds=3))
        method, path, body, _ = self.connection.request.call_args.args
        self.assertEqual("POST", method)
        self.assertTrue(path.endswith("/" + SID + ".json"))
        self.assertEqual(["canceled"], parse_qs(body)["Status"])
        self.assertEqual(["canceled"], self.outcome())
        self.assertTrue(self.store.get_conversation(cid)["opted_out"])

    def test_reply_during_remote_check_prevents_submission(self):
        cid = self.start()
        def reply(awb, **kw):
            self.agent.process(cid, "hello")
            return {"awb": awb, "phone": NUMBER}
        self.tms.get_case.side_effect = reply
        self.worker.tick(self.due())
        self.http.assert_not_called()
        self.assertEqual(["canceled"], self.outcome())

    def test_tms_optout_closed_case_number_change_and_outage(self):
        self.tms.get_case.side_effect = [None, {"awb": "1", "opted_out": True},
                                         {"awb": "2", "phone": "8888888888"}, TMSUnavailable("offline")]
        for i, status in enumerate(["canceled", "canceled", "number_changed", "tms_unavailable"]):
            self.start(str(i))
            self.worker.tick(self.due(str(i)))
            self.assertEqual([status], self.outcome(str(i)))
        self.http.assert_not_called()

    def test_new_ndr_cancels_old_voice_job_before_or_after_poll(self):
        for awb in ("before", "after"):
            event = {"awb": awb, "phone": NUMBER, "ndr_id": "original", "ndr_reason": "CUSTOMER_NOT_REACHABLE"}
            cid, _, _ = self.agent.receive_ndr(event)
            conversation = self.store.update_conversation(cid, reminder_due_at="2000-01-01T00:00:00+00:00")
            self.assertTrue(self.agent.send_reminder(conversation))
            next_event = {**event, "ndr_id": "next"}
            self.tms.get_case.side_effect = [next_event]
            if awb == "after":
                self.assertTrue(self.agent.receive_ndr(next_event)[2])
            self.worker.tick(self.due(awb))
            self.assertEqual(["canceled"], self.outcome(awb))
        self.http.assert_not_called()

    def test_no_redial_on_timeout_or_second_shipment(self):
        self.start()
        self.connection.getresponse.side_effect = TimeoutError()
        self.worker.tick(self.due())
        self.worker.tick(self.due())
        self.assertEqual(["unknown"], self.outcome())
        self.start("OTHER")
        self.worker.tick(self.due("OTHER"))
        self.assertEqual(["suppressed"], self.outcome("OTHER"))
        self.connection.request.assert_called_once()

    def test_restart_after_claim_never_redials(self):
        self.start()
        due = self.due()
        job = self.store.voice_jobs(due.isoformat())[0]
        self.assertTrue(self.store.claim_voice(job, due.isoformat(), (due - timedelta(days=1)).isoformat()))
        VoiceFallback(Store(self.store.path), CONFIG, lambda cid: self.tms).tick(due)
        self.assertEqual(["unknown"], self.outcome())
        self.http.assert_not_called()

    def test_rejection_keeps_only_numeric_diagnostics_and_never_redials(self):
        self.start()
        self.response.status = 400
        self.response.read.return_value = json.dumps({"code": 21219, "message": NUMBER,
                                                       "more_info": CONFIG.token}).encode()
        self.worker.tick(self.due())
        self.worker.tick(self.due())
        events = self.store.list_events("TEST")
        outcome = next(e["details"] for e in events if e["kind"] == "voice_call_finished")
        self.assertEqual({"status": "rejected", "http_status": 400, "code": "21219"}, outcome)
        self.assertNotIn(NUMBER, json.dumps(events))
        self.assertNotIn(CONFIG.token, json.dumps(events))
        self.connection.request.assert_called_once()

    def test_trial_sample_uses_hosted_url_only_in_demo(self):
        demo = replace(CONFIG, demo=True, trial_template=True)
        TwilioCalls(demo).place(NUMBER, "en")
        form = parse_qs(self.connection.request.call_args.args[2])
        self.assertEqual({"To", "From", "Url"}, set(form))
        self.assertEqual(["https://webhooks.twilio.com/v1/Voice/Template/voice_text_to_speech"], form["Url"])
        TwilioCalls(replace(demo, demo=False)).place(NUMBER, "en")
        form = parse_qs(self.connection.request.call_args.args[2])
        self.assertNotIn("Url", form)
        self.assertEqual([twiml("en")], form["Twiml"])

    def test_bin_request_uses_url_only_for_explicit_demo(self):
        url = "https://handler.twilio.com/twiml/EH" + "a" * 32
        demo = replace(CONFIG, demo=True, demo_twiml_url=url)
        self.assertNotIn(url, repr(demo))
        TwilioCalls(demo).place(NUMBER, "en")
        self.connection.request.assert_called_once()
        self.assertEqual({"From": [CONFIG.caller], "To": [NUMBER], "Url": [url]},
                         parse_qs(self.connection.request.call_args.args[2]))
        with self.assertRaises(ValueError):
            replace(demo, demo=False)
        with self.assertRaises(ValueError):
            replace(demo, trial_template=True)

    def test_worker_url_demo_is_explicit_and_preview_does_not_call(self):
        from scripts import demo_voice

        url = "https://dellivery-voice.demo-account.workers.dev/voice"
        with patch.dict(os.environ, {"TWILIO_DEMO_TWIML_URL": url}), \
                patch("sys.argv", ["demo_voice.py", "--twiml-url"]), patch("builtins.print") as output:
            self.assertEqual(0, demo_voice.main())
            self.assertNotIn(url, str(output.call_args_list))
        self.http.assert_not_called()
        for bad in (url + "?to=123", url + "/more", url.replace("https:", "http:"),
                    url.replace(".dev/", ".dev.example.org/"), url.replace("demo-account", "user@demo-account")):
            with self.assertRaises(ValueError):
                replace(CONFIG, demo=True, demo_twiml_url=bad)
        demo = replace(CONFIG, demo=True, demo_twiml_url=url)
        TwilioCalls(demo).place(NUMBER, "en")
        self.connection.request.assert_called_once()
        self.assertEqual({"From": [CONFIG.caller], "To": [NUMBER], "Url": [url]},
                         parse_qs(self.connection.request.call_args.args[2]))

    def test_bin_preview_is_offline_and_fails_closed(self):
        from scripts import demo_voice

        url = "https://handler.twilio.com/twiml/EH" + "1" * 32
        with patch.dict(os.environ, {"TWILIO_DEMO_TWIML_URL": url}), patch("sys.stderr"), \
                patch("builtins.print") as output, patch("sys.argv", ["demo_voice.py", "--twiml-bin"]):
            self.assertEqual(0, demo_voice.main())
            self.assertNotIn(url, str(output.call_args_list))
            for bad in ("", url + "?key=123", url.replace("https:", "http:"), url.replace("twilio.com", "example.org")):
                os.environ["TWILIO_DEMO_TWIML_URL"] = bad
                with self.assertRaises(SystemExit) as error:
                    demo_voice.main()
                self.assertEqual(2, error.exception.code)
        with patch("sys.argv", ["demo_voice.py", "--print-twiml"]), patch("builtins.print") as output:
            self.assertEqual(0, demo_voice.main())
            output.assert_called_once_with(twiml("en"))
        self.http.assert_not_called()

    def test_nested_trial_rejection_is_redacted(self):
        self.start()
        self.response.status = 400
        self.response.read.return_value = json.dumps({"error": {"message": "Invalid TwiML for " + NUMBER,
                                                                "code": "400"}}).encode()
        self.worker.tick(self.due())
        events = self.store.list_events("TEST")
        details = next(e["details"] for e in events if e["kind"] == "voice_call_finished")
        self.assertEqual({"status": "rejected", "http_status": 400, "reason": "voice instructions"}, details)
        self.assertNotIn(NUMBER, json.dumps(events))
        self.connection.request.assert_called_once()

    def test_rejected_non_json_body_remains_rejected(self):
        self.start()
        self.response.status = 403
        self.response.read.return_value = b"Forbidden"
        self.worker.tick(self.due())
        self.assertEqual(["rejected"], self.outcome())

    def test_personal_demo_accepts_2259_and_stops_at_2300_ist(self):
        from scripts import demo_voice

        class Clock(datetime):
            current = datetime(2026, 12, 25, 22, 59, tzinfo=IST)

            @classmethod
            def now(cls, tz=None):
                return cls.current.astimezone(tz)

        def advance(seconds):
            Clock.current += timedelta(seconds=seconds)

        self.assertEqual(datetime(2026, 12, 26, 10, tzinfo=IST), calling_time(Clock.current))
        self.respond("completed")
        with patch.object(demo_voice, "settings", SimpleNamespace(voice=None)), \
                patch.object(VoiceConfig, "provider_settings", return_value=CONFIG), \
                patch.object(demo_voice, "datetime", Clock), patch("app.agent.datetime", Clock), \
                patch("app.voice.datetime", Clock), patch("time.sleep", advance), \
                patch("sys.argv", ["demo_voice.py", "--call-my-number"]), \
                patch("builtins.print"), patch("sys.stderr"):
            self.assertEqual(0, demo_voice.main())
            Clock.current = Clock.current.replace(hour=23, minute=0, second=0)
            with self.assertRaises(SystemExit) as error:
                demo_voice.main()
            self.assertEqual(2, error.exception.code)
        self.connection.request.assert_called_once()
        self.assertEqual({"To", "From", "Twiml"}, set(parse_qs(self.connection.request.call_args.args[2])))

    def test_local_window_and_stale_job(self):
        evening = datetime(2026, 12, 23, 18, tzinfo=IST)
        self.assertEqual(datetime(2026, 12, 24, 10, tzinfo=IST), calling_time(evening))
        self.assertEqual(datetime(2026, 12, 23, 10, tzinfo=IST), calling_time(evening.replace(hour=7)))
        self.start()
        self.worker.tick(self.due() + timedelta(hours=2))
        self.assertEqual(["expired"], self.outcome())
        self.http.assert_not_called()

    def test_language_templates_are_fixed_and_do_not_record(self):
        for lang, expected in {"ta": "ta-IN", "hi": "hi-IN", "hinglish": "hi-IN", "en": "en-IN"}.items():
            root = ET.fromstring(twiml(lang))
            self.assertEqual(["Say", "Hangup"], [x.tag for x in root])
            self.assertEqual(expected, root[0].attrib["language"])

    def test_open_only_lookup_never_falls_back_to_closed(self):
        client = object.__new__(TMSClient)
        client.get_shipment = Mock(return_value={"awb": "TEST"})
        client._find_operation = Mock(return_value={"path": "/v1/ndr"})
        client._request = Mock(return_value={"ndr_events": []})
        self.assertIsNone(client.get_case("TEST", open_only=True))
        client._request.assert_called_once_with("GET", "/v1/ndr", query={"awb": "TEST", "status": "open"})
