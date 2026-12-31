"""Run with: python3 -m unittest discover tests. Uses a pretend Garmin server and a throwaway Keychain entry, never the real key."""
import base64
import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pensieve"))
import garmin as g
import tracker

TODAY = date(2026, 12, 31)
KEYCHAIN = "personal-tracker-garmin-test-%d" % os.getpid()  # runs side by side don't clash
MS = 1798675200000  # 2026-12-31 00:00 as Garmin writes local times


class FakeGarmin:
    """Answers like Garmin's documented responses, and refuses what the real one refuses."""
    def __init__(self):
        self.key, self.calls, self.logins, self.fail, self.tokens = "good-key", [], 0, {}, []
        self.activities = [dict(activityId=i, activityName="Run %d" % i, startTimeLocal="2026-12-30 07:00:00",
                                activityType={"typeKey": "running"}, duration=1800.4, distance=5000.0,
                                averageHR=150, startLatitude=1.23) for i in range(130)]
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                fake.logins += 1
                if self.headers["Authorization"] == "ApiKey deleted-key":
                    return self.send(404, "{}")
                if self.headers["Authorization"] != "ApiKey " + fake.key:
                    return self.send(401, "no")
                claim = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")
                fake.tokens.append("h.%s.s%d" % (claim, fake.logins))
                self.send(200, fake.tokens[-1])

            def do_GET(self):
                url = urlparse(self.path)
                fake.calls.append(self.path)
                if not fake.tokens or self.headers["Authorization"] != "Bearer " + fake.tokens[-1]:
                    return self.send(401, "no")
                for part, codes in fake.fail.items():
                    if part in url.path and codes:
                        return self.send(codes.pop(0), "{}", {"Retry-After": "0", "Location": "/elsewhere"})
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                found = re.findall(r"\d{4}-\d\d-\d\d", self.path)
                start, end = date.fromisoformat(found[0]), date.fromisoformat(found[-1])
                if (end - start).days >= 28:
                    return self.send(400, "{}")
                self.send(200, fake.answer(url.path, q, start, end))

            def send(self, code, body, headers=None):
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, path, q, start, end):
        span = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
        if "dailysummaries" in path:
            out = {"data": [dict(calendarDate=d, movement={"steps": {"value": 8000, "goal": 7500}},
                                 heartRate={"restingValue": 41, "minValue": 41}, stress={"avgLevel": -1}, bodyBattery={"latestValue": 61},
                                 wellnessChronology={"endTimestampLocal": d + "T09:30:00.0"}) for d in span]}
        elif "usersummary/daily" in path:
            out = {"calendarDate": span[0], "restingHeartRate": None if span[0] == "2026-12-30" else 55}
        elif "dailySleep" in path:
            out = [dict(calendarDate=d, sleepTimeSeconds=27000, sleepStartTimestampLocal=MS - 3600000,
                        sleepScores={"overall": {"value": 82}}) for d in span]
            out.insert(0, dict(calendarDate=None, sleepTimeSeconds=None, sleepScores=None))  # a night without data
        elif "hrv" in path:
            out = {"hrvSummaries": [dict(calendarDate=d, lastNightAvg=48, status="BALANCED") for d in span]}
        elif "bodyBattery" in path:
            out = [dict(date=d, bodyBatteryValuesArray=[[MS, 40], [MS + 180000, None], [MS + 360000, 42]]) for d in span]
        elif "dailyHeartRate" in path:
            out = dict(heartRateValueDescriptors=[{"index": 0, "key": "timestamp"}, {"index": 1, "key": "heartrate"}],
                       heartRateValues=[[MS, 60], [MS + 120000, None], [MS + 240000, 64]])
        elif "maxmet" in path:
            out = [{"generic": {"calendarDate": span[-1], "vo2MaxPreciseValue": 44.3}, "cycling": None}]
        elif "activities" in path:
            mine = [a for a in self.activities if span[0] <= a["startTimeLocal"][:10] <= span[-1]]
            out = mine[int(q["start"]):int(q["start"]) + int(q["limit"])]
        elif "fitnessage" in path:
            out = {"fitnessAge": 29.5}
        else:
            return ""  # weight: a successful answer with nothing in it
        return json.dumps(out)


class Garmin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "health.db"
        self.fake = FakeGarmin()
        self.addCleanup(self.fake.server.server_close)
        self.addCleanup(self.fake.server.shutdown)
        self.db = g.connect(self.path)
        self.addCleanup(self.db.close)
        self.client = g.Client("good-key", self.fake.url, pause=0)

    def sync(self, **kw):
        return g.sync(self.db, self.client, today=TODAY, **kw)

    def asked(self, part):
        return [c for c in self.fake.calls if part in c]

    def test_first_sync_goes_back_90_days_in_ranges_garmin_accepts(self):
        self.assertEqual(self.sync(), {})
        rows = g.days(self.db)
        self.assertEqual((len(rows), rows[-1]["day"]), (90, "2026-12-31"))
        self.assertEqual(len(self.asked("dailysummaries")), 4)
        self.assertEqual(len(self.asked("dailyHeartRate")), 14)
        self.assertEqual(len(self.asked("usersummary/daily")), 90)
        self.assertEqual(self.fake.logins, 1)

    def test_later_sync_fetches_only_recent_days(self):
        self.sync(days=5)
        noon = datetime(2026, 12, 31, 12).timestamp()
        self.db.execute("UPDATE sync SET ok=?", (noon,))
        self.fake.calls.clear()
        self.sync()
        self.assertIn("startDate=2026-12-29&endDate=2026-12-31", self.asked("dailysummaries")[0])
        self.assertEqual(len(self.fake.calls), 15)  # 7 ranges + a second page of activities + 2 x 3 days + 1

    def test_readable_values(self):
        self.sync(days=2)
        d = g.days(self.db)[-1]
        self.assertEqual((d["steps"], d["resting_hr"], d["body_battery_now"], d["sleep_score"], d["sleep_min"],
                          d["hrv_night"], d["vo2max"], d["fitness_age"]), (8000, 55, 61, 82, 450, 48, 44.3, 29.5))
        self.assertIsNone(g.days(self.db)[-2]["resting_hr"])  # not the day's minimum, 41
        self.assertIsNone(d["stress_avg"])  # Garmin's -1 means not enough data
        self.assertEqual(d["sleep_start"], "2026-12-30T23:00:00")
        self.assertEqual(d["watch_data_until"], "2026-12-31T09:30:00")
        s = g.series(self.db, "2026-12-31")
        self.assertEqual(s["heart_rate"], [[MS, 60], [MS + 240000, 64]])
        self.assertEqual(s["body_battery"], [[MS, 40], [MS + 360000, 42]])

    def test_activity_pages_and_deletions(self):
        self.sync(days=3)
        self.assertEqual(len(g.activities(self.db)), 130)
        self.assertNotIn("startLatitude", g.activities(self.db)[0])
        self.fake.activities.pop()
        self.sync(days=3)
        self.assertEqual(len(g.activities(self.db)), 129)

    def test_weight_in_grams_or_kg(self):
        self.assertEqual((g.grams_to_kg(70500), g.grams_to_kg(70.5), g.grams_to_kg(None)), (70.5, 70.5, None))

    def test_slow_down_is_retried(self):
        self.fake.fail = {"dailysummaries": [429, 429]}
        self.assertEqual(self.sync(days=2), {})

    def test_slow_down_too_often_stops_the_sync(self):
        self.fake.fail = {"dailysummaries": [429] * 3}
        self.assertEqual(list(self.sync(days=2)), ["summary"])
        self.assertEqual(self.asked("dailySleep"), [])

    def test_early_expired_token_is_replaced_once(self):
        self.fake.fail = {"dailysummaries": [401]}
        self.assertEqual(self.sync(days=2), {})
        self.assertEqual(self.fake.logins, 2)

    def test_one_failing_dataset_keeps_old_data_and_the_rest_continue(self):
        self.sync(days=2)
        self.fake.fail = {"hrv": [500]}
        self.assertEqual(self.sync(days=2), {"hrv": "Garmin answered 500."})
        self.assertEqual(g.days(self.db)[-1]["hrv_night"], 48)
        state = g.status(self.db)
        self.assertEqual(state["hrv"]["error"], "Garmin answered 500.")
        self.assertIsNotNone(state["hrv"]["last_ok"])
        self.assertIsNone(state["fitness_age"]["error"])

    def test_redirects_are_not_followed(self):
        self.fake.fail = {"hrv": [302]}
        self.assertEqual(self.sync(days=2), {"hrv": "Garmin answered 302."})
        self.assertEqual(self.asked("elsewhere"), [])

    def test_refused_key(self):
        self.client.key = "old-key"
        errors = self.sync(days=2)
        self.assertEqual(list(errors), ["summary"])
        self.assertIn("did not accept the key (401)", errors["summary"])
        self.assertNotIn("old-key", errors["summary"])

    def test_deleted_key(self):
        self.client.key = "deleted-key"
        self.assertIn("did not accept the key (404)", self.sync(days=2)["summary"])

    def test_odd_keys_are_refused_before_use(self):
        for bad in ("", None, "a b", 'a"b', "a\\b", "a\nurl = http://x", "é"):
            with self.assertRaises(g.GarminError):
                g.Client(bad)

    def test_key_and_token_are_never_in_arguments_or_files(self):
        real, seen = subprocess.run, []
        with mock.patch.object(g.subprocess, "run", side_effect=lambda a, **k: seen.append(a) or real(a, **k)):
            self.sync(days=2)
        secrets = ["good-key"] + self.fake.tokens
        self.assertTrue(seen)
        for text in [" ".join(a) for a in seen]:
            self.assertFalse([s for s in secrets if s in text])
        for f in self.path.parent.iterdir():
            self.assertEqual(f.stat().st_mode & 0o077, 0, f.name)
            self.assertFalse([s for s in secrets if s.encode() in f.read_bytes()], f.name)

    def test_keychain(self):
        self.addCleanup(g.remove_key, KEYCHAIN)
        key = "dummy-" + "x" * 2000
        g.save_key(key, KEYCHAIN)
        self.assertEqual(g.load_key(KEYCHAIN), key)
        g.save_key("second", KEYCHAIN)
        self.assertEqual(g.load_key(KEYCHAIN), "second")
        self.assertTrue(g.remove_key(KEYCHAIN))
        self.assertIsNone(g.load_key(KEYCHAIN))

    def test_sleep_without_a_date_is_not_dropped_silently(self):
        with self.assertRaises(ValueError):
            g.rows_of("sleep", [dict(calendarDate=None, sleepTimeSeconds=100)], None)

    def test_copied_key(self):
        """Uses a pretend clipboard and saved key."""
        new = "GCDC_" + "n" * 100
        for copied, saved, want in ((" %s\n" % new, "old", new), (new, None, new), (new, new, "already saved"),
                                    ("hello", "old", "doesn't hold"), ("", "old", "doesn't hold"),
                                    ("GCDC_\\" + "n" * 90, "old", "doesn't hold")):
            with mock.patch.object(g, "clipboard", return_value=copied.encode()), \
                    mock.patch.object(g, "load_key", return_value=saved):
                if want == new:
                    self.assertEqual(g.copied_key(), new)
                    continue
                with self.assertRaises(SystemExit) as e:
                    g.copied_key()
                self.assertIn(want, str(e.exception))
                self.assertNotIn("nnnn", str(e.exception))

    def test_hidden_prompt_takes_a_long_paste_and_shows_nothing(self):
        self.check_prompt("k" * 3000, "k" * 3000)

    def test_hidden_prompt_cleans_up_a_messy_paste(self):
        self.check_prompt("\x1b[200~ \u201ckkk kkk\u200b\u201d \x1b[201~", "kkkkkk")

    def check_prompt(self, paste, key):
        out, paste = self.path.parent / "typed", paste.encode()
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(Path(g.__file__).parent)
            os.execv(sys.executable, [sys.executable, "-c", "import garmin,sys;"
                     "open(sys.argv[1],'w').write(garmin.read_hidden('Key: '))", str(out)])
        shown = b""
        while b"Key: " not in shown:
            shown += os.read(fd, 1000)
        for i in range(0, len(paste), 500):
            os.write(fd, paste[i:i + 500])
            time.sleep(0.02)
        os.write(fd, b"\r")
        try:
            while True:
                more = os.read(fd, 1000)
                if not more:
                    break
                shown += more
        except OSError:
            pass
        os.waitpid(pid, 0)
        os.close(fd)
        self.assertEqual(out.read_text(), key)
        self.assertNotIn(b"kk", shown)

    def test_local_server_syncs_and_serves(self):
        self.addCleanup(g.remove_key, KEYCHAIN)
        root = self.path.parent
        args = tracker.parser().parse_args([
            "serve", "--port", "0", "--db", str(root / "u.db"), "--time-db", str(root / "t.db"), "--activity-every", "0", "--config", str(root / "p.json"),
            "--claude", str(root), "--opencode", str(root / "none.db"), "--codex", str(root), "--omp", str(root / "omp"), "--t3", str(root / "t3.db"),
            "--linear", str(root), "--home", str(root), "--health-db", str(self.path), "--garmin-every", "0.005"])
        args.garmin_url, args.garmin_keychain = self.fake.url, KEYCHAIN
        client = g.Client
        fast = mock.patch.object(tracker.garmin, "Client", side_effect=lambda key, base: client(key, base, pause=0))
        fast.start()
        self.addCleanup(fast.stop)
        server = tracker.make_server(args)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def get(path, host="127.0.0.1"):
            url = "http://127.0.0.1:%d%s" % (server.server_port, path)
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Host": host})) as r:
                return json.load(r)

        with urllib.request.urlopen("http://127.0.0.1:%d/" % server.server_port) as r:
            page, rules = r.read().decode(), r.headers["Content-Security-Policy"]
        self.assertIn("<title>Pensieve</title>", page)
        self.assertIn("default-src 'none'", rules)
        self.assertIn("connect-src 'self'", rules)
        self.assertNotIn("innerHTML", page)  # names from Linear and Garmin must stay plain text
        outside = set(re.findall(r"https?://([^/)\s\"]+)", page)) - {"www.w3.org"}
        self.assertEqual(outside, {"incompetech.com", "creativecommons.org"})  # only the links in the music's credit
        self.assertNotRegex(page, r"(src|url\(|@import)[=\s\"'(]*https?:")  # nothing is loaded from outside
        self.assertIn("img-src 'self' data:; media-src 'self' blob:; base-uri 'none'", rules)
        base = "http://127.0.0.1:%d/art/" % server.server_port
        for name in set(re.findall(r"art/([\w.-]+\.(?:jpg|png|svg|mp3|ico))", page)) | {"i-%s.svg" % n for n in ("music", "play", "pause")} | {"p-%s.jpg" % n for n in ("ball", "body", "calls", "day", "night", "time", "tokens", "web")}:  # every picture and the music
            with urllib.request.urlopen(base + name) as r:
                self.assertRegex(r.headers["Content-Type"], r"^(image|audio)/")
                r.read()
        with urllib.request.urlopen(urllib.request.Request(base + "theme.mp3", headers={"Range": "bytes=10-19"})) as r:
            self.assertEqual((r.status, len(r.read())), (206, 10))
        for name in ("../tracker.py", "%2e%2e/tracker.py", "..%2ftracker.py", "tracker.py", ""):
            with self.assertRaises(urllib.error.HTTPError) as wrong:
                urllib.request.urlopen(base + name)
            self.assertEqual(wrong.exception.code, 404)
        self.assertEqual(get("/api/garmin")["days"], [])  # no key yet
        self.assertEqual(get("/api/garmin")["body"], [])
        g.save_key("good-key", KEYCHAIN)                   # typed in while the server runs
        limit = time.time() + 40
        while "fitness_age" not in get("/api/garmin")["sync"]["datasets"]:
            self.assertLess(time.time(), limit, "the first sync did not finish")
            if get("/api/garmin")["sync"]["datasets"]:
                args.garmin_every = 999  # the first sync is running; don't start another during cleanup
            time.sleep(0.05)
        today = date.today().isoformat()
        body = get("/api/garmin?from=%s&to=%s" % (today, today))
        self.assertEqual((len(body["days"]), body["days"][0]["steps"]), (1, 8000))
        self.assertEqual((body["sync"]["key_saved"], body["sync"]["error"]), (True, None))
        self.assertEqual(len(get("/api/garmin/day")["heart_rate"]), 2)
        for path, host, code in (("/api/garmin?from=nope", "127.0.0.1", 400), ("/api/garmin", "evil.example", 403)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                get(path, host)
            self.assertEqual(e.exception.code, code)


if __name__ == "__main__":
    unittest.main()
