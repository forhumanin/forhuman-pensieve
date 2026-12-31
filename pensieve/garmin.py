#!/usr/bin/env python3
"""Your own health data from Garmin's Personal API, kept in a private database on this Mac.

  python3 garmin.py key             type your Garmin key in private, check it, save it in the Keychain
  python3 garmin.py key --clipboard the same, with the key you just copied
  python3 garmin.py key --remove    delete the saved key from this Mac
  python3 garmin.py sync            fetch what is new (the first time: the last 90 days)
  python3 garmin.py sync --days 365 fetch a longer stretch again
  python3 garmin.py status          last sync, errors and day counts (no health values)

The API is read-only. Data is as fresh as the watch's last sync with the Garmin Connect app.
"""
import argparse
import base64
import json
import os
import re
import sqlite3
import subprocess
import sys
import termios
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from paths import DATA

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"
KEYCHAIN = "personal-tracker-garmin"
FIRST_DAYS = 90    # how far back the first sync goes
OVERLAP = 3        # days fetched again every time, because the watch can upload late
SERIES_DAYS = 14   # heart rate through the day needs one request per day, so it goes back less
CHUNK = 28         # the longest range that every range endpoint accepts

# name: (path, "range" for {start}/{end} or "day" for one request per day)
DATASETS = {
    "summary": ("/usersummary-service/v2/dailysummaries?startDate={start}&endDate={end}", "range"),
    "sleep": ("/sleep-service/sleep/dailySleepSummariesByDate?startDate={start}&endDate={end}", "range"),
    "hrv": ("/hrv-service/hrv/daily/{start}/{end}", "range"),
    "body_battery": ("/wellness-service/wellness/bodyBattery/reports/daily?startDate={start}&endDate={end}"
                     "&chunks=96", "range"),  # lowest and highest reading of every 15 minutes
    "vo2max": ("/metrics-service/metrics/maxmet/daily/{start}/{end}", "range"),
    "weight": ("/weight-service/weight/all/{start}/{end}", "range"),
    "activity": ("/activitylist-service/activities/search/activities?startDate={start}&endDate={end}"
                 "&start={offset}&limit=100", "range"),
    "daily": ("/usersummary-service/usersummary/daily?calendarDate={start}", "day"),
    "heart_rate": ("/wellness-service/wellness/dailyHeartRate?date={start}", "day"),
    "fitness_age": ("/fitnessage-service/fitnessage/v2/{end}", "today"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw (  -- Garmin's answers, unchanged; readable values are worked out from them
  dataset TEXT, day TEXT, item TEXT, json TEXT NOT NULL, fetched REAL NOT NULL,
  PRIMARY KEY (dataset, day, item)
);
CREATE TABLE IF NOT EXISTS sync (dataset TEXT PRIMARY KEY, ok REAL, tried REAL, error TEXT);
"""


class GarminError(Exception):
    """A failed request. stop=True means the other requests would fail too."""
    def __init__(self, message, stop=False):
        super().__init__(message)
        self.stop = stop


# ---------- key ----------

def save_key(key, service=KEYCHAIN):
    # Goes in through stdin, so the key is never in a file, shell history or the process list.
    cmd = "add-generic-password -U -a api-key -s %s -X %s\n" % (service, key.encode().hex())
    subprocess.run(["/usr/bin/security", "-i"], input=cmd, text=True, capture_output=True)
    if load_key(service) != key:
        raise GarminError("The Keychain did not save the key.")


def load_key(service=KEYCHAIN):
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-a", "api-key", "-s", service, "-w"],
                       capture_output=True, text=True)
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def remove_key(service=KEYCHAIN):
    return subprocess.run(["/usr/bin/security", "delete-generic-password", "-a", "api-key", "-s", service],
                          capture_output=True).returncode == 0


def clipboard():
    return subprocess.run(["/usr/bin/pbpaste"], capture_output=True).stdout


def clean(raw):
    text = re.sub(r"\x1b\[20[01]~", "", raw.decode("utf-8", "replace"))
    # A key has no spaces, line breaks, quotes or invisible characters; a copied one can.
    return "".join(c for c in text if c.isprintable() and c not in " \"'\u201c\u201d\u2018\u2019")


def read_hidden(prompt):
    """Like getpass, but without the terminal's 1,024 character limit on a line. Ctrl+V pastes too."""
    fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    old = termios.tcgetattr(fd)
    new = termios.tcgetattr(fd)
    new[3] &= ~(termios.ECHO | termios.ICANON | termios.IEXTEN)
    text = b""
    try:
        termios.tcsetattr(fd, termios.TCSAFLUSH, new)
        os.write(fd, prompt.encode())
        while True:
            c = os.read(fd, 1)
            if c in (b"\n", b"\r", b"\x04", b""):
                break
            if c == b"\x16":
                text += clipboard()
            else:
                text = text[:-1] if c in (b"\x7f", b"\x08") else text + c
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, old)
        os.write(fd, b"\n")
        os.close(fd)
    return clean(text)


# ---------- requests ----------

class Client:
    """Makes one request at a time. The 24-hour access token stays in memory."""
    def __init__(self, key, base=BASE_URL, pause=0.3):
        # Only characters that are safe inside curl's quoted config lines.
        if not re.fullmatch(r"[!#-\[\]-~]+", key or ""):
            raise GarminError("That has characters a Garmin key can't have. Copy only the key itself.", True)
        self.key, self.base, self.pause = key, base, pause
        self.token, self.expires = None, 0

    def curl(self, path, auth, accept, post=False):
        # macOS's own Python lacks TLS 1.3, which Garmin requires; macOS's curl has it.
        # -q ignores ~/.curlrc, -K - reads the headers from stdin, and redirects aren't followed.
        lines = ['url = "%s"' % (self.base + path), 'header = "Authorization: %s"' % auth,
                 'header = "Accept: %s"' % accept]
        if post:
            lines += ['request = "POST"', 'header = "Content-Length: 0"']
        r = subprocess.run(["/usr/bin/curl", "-q", "-sS", "--globoff", "--max-time", "60",
                            "-w", "\n%{http_code} %header{retry-after}", "-K", "-"],
                           input="\n".join(lines).encode(), capture_output=True)
        if r.returncode:
            raise GarminError("Can't reach Garmin: " + r.stderr.decode("utf-8", "replace").strip()[:200], True)
        body, _, tail = r.stdout.decode("utf-8", "replace").rpartition("\n")
        code, _, wait = tail.partition(" ")
        return int(code), body, wait.strip()

    def send(self, *args, **kw):
        for attempt in range(3):
            time.sleep(self.pause)
            code, body, wait = self.curl(*args, **kw)
            if code != 429:
                return code, body
            seconds = int(wait) if wait.isdigit() else 15 * (attempt + 1)
            if attempt == 2 or seconds > 120:
                break
            time.sleep(seconds)
        raise GarminError("Garmin asked us to slow down (429). The next sync tries again.", True)

    def login(self):
        code, body = self.send(TOKEN_PATH, "ApiKey " + self.key, "*/*", post=True)
        if code in (400, 401, 403, 404):  # 404: a key that was deleted on Garmin's page
            raise GarminError("Garmin did not accept the key (%d). It may be mistyped, expired or deleted. "
                              "Make a new one at %s" % (code, KEY_PAGE), True)
        if code != 200:
            raise GarminError("Garmin's login answered %d." % code, True)
        token = body.strip().strip('"')
        try:
            part = token.split(".")[1]
            self.expires = float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
        except (IndexError, KeyError, TypeError, ValueError):
            raise GarminError("Garmin's login gave an answer this program doesn't understand.", True)
        if not re.fullmatch(r"[\w.-]+", token):
            raise GarminError("Garmin's login gave an answer this program doesn't understand.", True)
        self.token = token

    def get(self, path):
        """The decoded answer, or None when Garmin has nothing for it."""
        for retry in (True, False):
            if not self.token or self.expires - time.time() < 300:
                self.login()
            code, body = self.send(path, "Bearer " + self.token, "application/json")
            if code != 401 or not retry:
                break
            self.token = None  # revoked early: get one new token, then give up
        if code == 204 or (code == 200 and not body.strip()):
            return None
        if code != 200:
            raise GarminError("Garmin answered %d." % code, code == 401)
        try:
            return json.loads(body)
        except ValueError:
            raise GarminError("Garmin's answer was not JSON.")


# ---------- sync ----------

def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600))
    os.chmod(path, 0o600)
    db = sqlite3.connect(str(path), timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def rows_of(name, data, day):
    """(day, item, record) for every record in one of Garmin's answers. day is for one-day answers."""
    if data is None:
        return []
    if name in ("daily", "heart_rate"):
        return [(day, "", data)]
    if name == "fitness_age":
        found = data[0] if isinstance(data, list) and data else data
        return [(day, "", found)] if found else []
    if name == "summary":
        data = data.get("data") or []
    elif name == "hrv":
        data = data.get("hrvSummaries") or []
    out = []
    for r in data:
        item = ""
        if name == "activity":
            when, item = r.get("startTimeLocal"), str(r["activityId"])
        elif name == "vo2max":
            when = (r.get("generic") or r.get("cycling") or {}).get("calendarDate")
        elif name == "weight":
            when, item = r.get("calendarDate"), str(r.get("timestampGMT") or "")
        else:
            when = r.get("calendarDate") or r.get("date")
            if name == "sleep" and not when and not r.get("sleepTimeSeconds"):
                continue  # Garmin's record for a night without sleep data: every field is null
        out.append((date.fromisoformat(str(when)[:10]).isoformat(), item, r))
    return out


def fetch(client, name, start, end):
    path = DATASETS[name][0]
    if name != "activity":
        return rows_of(name, client.get(path.format(start=start, end=end)), start.isoformat())
    rows, offset = [], 0
    while True:
        page = rows_of(name, client.get(path.format(start=start, end=end, offset=offset)), None)
        rows += page
        offset += 100
        if len(page) < 100:
            return rows


def pieces(kind, start, end):
    if kind == "today":
        return [(end, end)]
    step = CHUNK if kind == "range" else 1
    out = []
    while end >= start:  # newest first, so a stopped sync still has the latest days
        out.append((max(start, end - timedelta(days=step - 1)), end))
        end -= timedelta(days=step)
    return out


def sync(db, client, days=None, today=None, say=lambda text: None):
    """Fetch every dataset. One that fails keeps its old data and is tried again next time."""
    today = today or date.today()
    failed = {}
    for name, (_, kind) in DATASETS.items():
        state = db.execute("SELECT ok FROM sync WHERE dataset=?", (name,)).fetchone()
        if days:
            span = days
        elif state and state["ok"]:
            span = (today - date.fromtimestamp(state["ok"])).days + OVERLAP
        else:
            span = FIRST_DAYS
        if name == "heart_rate":
            span = min(span, SERIES_DAYS)
        now, count, error, stop = time.time(), 0, None, False
        try:
            for start, end in pieces(kind, today - timedelta(days=span - 1), today):
                rows = fetch(client, name, start, end)
                with db:
                    if name in ("activity", "weight"):  # these can be deleted or moved in Garmin Connect
                        db.execute("DELETE FROM raw WHERE dataset=? AND day BETWEEN ? AND ?",
                                   (name, start.isoformat(), end.isoformat()))
                    db.executemany("INSERT OR REPLACE INTO raw VALUES (?,?,?,?,?)",
                                   [(name, d, i, json.dumps(r), now) for d, i, r in rows])
                count += len(rows)
        except GarminError as e:
            error, stop = str(e), e.stop
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            error = "Garmin's answer had an unexpected shape (%s)." % type(e).__name__
        with db:
            db.execute("INSERT OR IGNORE INTO sync(dataset) VALUES (?)", (name,))
            db.execute("UPDATE sync SET tried=?, error=?, ok=CASE WHEN ? THEN ok ELSE ? END WHERE dataset=?",
                       (now, error, error is not None, now, name))
        say("%-13s %s" % (name, error or "%d saved" % count))
        if error:
            failed[name] = error
        if stop:
            break
    return failed


# ---------- readable values ----------

def pick(record, path):
    for part in path.split("."):
        record = record.get(part) if isinstance(record, dict) else None
    return record


def clock(value):
    """Garmin's local times come as text, or as milliseconds already moved to local time."""
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
    return value[:19].replace(" ", "T") if isinstance(value, str) else None


def level(value):
    return value if isinstance(value, (int, float)) and value >= 0 else None  # negative: not enough data


def minutes(value):
    return round(value / 60) if isinstance(value, (int, float)) else None


def grams_to_kg(value):
    if not isinstance(value, (int, float)):
        return None
    return round(value / 1000 if value > 500 else value, 2)  # the docs say kg, but the API sends grams


SUMMARY = {
    "steps": "movement.steps.value", "steps_goal": "movement.steps.goal",
    "distance_m": "movement.steps.distanceInMeters", "floors": "movement.floorsAscended.value",
    "calories": "calories.burnedTotal", "active_calories": "calories.burnedActive",
    "min_hr": "heartRate.minValue", "max_hr": "heartRate.maxValue",
    "moderate_min": "intensityMinutes.moderate", "vigorous_min": "intensityMinutes.vigorous",
    "stress_avg": "stress.avgLevel", "stress_max": "stress.maxLevel",
    "body_battery_now": "bodyBattery.latestValue", "body_battery_high": "bodyBattery.maxValue",
    "body_battery_low": "bodyBattery.minValue", "respiration_avg": "respiration.avgValue",
    "spo2_avg": "pulseOx.avgValue", "water_ml": "hydration.consumedInFractionalMl",
}


def readable(name, r):
    """The dashboard's values from one Garmin record."""
    if name == "summary":
        out = {k: level(pick(r, p)) for k, p in SUMMARY.items()}
        out["watch_data_until"] = clock(pick(r, "wellnessChronology.endTimestampLocal"))
        return out
    if name == "daily":
        # The summary has this too, but fills in the day's lowest heart rate when there is no resting value.
        return {"resting_hr": level(r.get("restingHeartRate"))}
    if name == "sleep":
        return {
            "sleep_score": pick(r, "sleepScores.overall.value"), "sleep_min": minutes(r.get("sleepTimeSeconds")),
            "deep_min": minutes(r.get("deepSleepSeconds")), "light_min": minutes(r.get("lightSleepSeconds")),
            "rem_min": minutes(r.get("remSleepSeconds")), "awake_min": minutes(r.get("awakeSleepSeconds")),
            "nap_min": minutes(r.get("napTimeSeconds")),
            "sleep_start": clock(r.get("sleepStartTimestampLocal")), "sleep_end": clock(r.get("sleepEndTimestampLocal"))}
    if name == "hrv":
        return {"hrv_night": r.get("lastNightAvg"), "hrv_week": r.get("weeklyAvg"), "hrv_status": r.get("status")}
    if name == "vo2max":
        best = r.get("generic") or r.get("cycling") or {}
        return {"vo2max": best.get("vo2MaxPreciseValue") or best.get("vo2MaxValue")}
    if name == "weight":
        return {"weight_kg": grams_to_kg(r.get("weight")), "body_fat_pct": r.get("bodyFat")}
    if name == "fitness_age":
        return {"fitness_age": r.get("fitnessAge")}
    return {}


def days(db, start=None, end=None):
    """One dict per day, oldest first. A value Garmin doesn't have is null or left out."""
    out = {}
    for r in db.execute("SELECT dataset, day, json FROM raw WHERE day>=? AND day<=? AND dataset NOT IN "
                        "('activity','heart_rate','body_battery') ORDER BY day, dataset, item",
                        (start or "0000", end or "9999")):
        out.setdefault(r["day"], {"day": r["day"]}).update(readable(r["dataset"], json.loads(r["json"])))
    return list(out.values())


def activities(db, start=None, end=None):
    out = []
    for row in db.execute("SELECT day, json FROM raw WHERE dataset='activity' AND day>=? AND day<=?",
                          (start or "0000", end or "9999")):
        r = json.loads(row["json"])
        out.append({"id": r["activityId"], "day": row["day"], "name": r.get("activityName"),
                    "type": pick(r, "activityType.typeKey"), "start": clock(r.get("startTimeLocal")),
                    "minutes": minutes(r.get("duration")), "distance_m": r.get("distance"),
                    "calories": r.get("calories"), "avg_hr": r.get("averageHR"), "max_hr": r.get("maxHR"),
                    "training_load": r.get("activityTrainingLoad")})
    return sorted(out, key=lambda a: a["start"] or "", reverse=True)


def series(db, day):
    """Heart rate and Body Battery through one day, as [Unix milliseconds, value]."""
    out = {"day": day, "heart_rate": [], "body_battery": []}
    for name, values, names, index, key, wanted in (
            ("heart_rate", "heartRateValues", "heartRateValueDescriptors", "index", "key", "heartrate"),
            ("body_battery", "bodyBatteryValuesArray", "bodyBatteryValueDescriptorDTOList",
             "bodyBatteryValueDescriptorIndex", "bodyBatteryValueDescriptorKey", "bodyBatteryLevel")):
        row = db.execute("SELECT json FROM raw WHERE dataset=? AND day=?", (name, day)).fetchone()
        r = json.loads(row["json"]) if row else {}
        columns = {d.get(key): d.get(index) for d in r.get(names) or []}
        t, v = columns.get("timestamp", 0), columns.get(wanted, 1)
        out[name] = [[p[t], p[v]] for p in r.get(values) or [] if len(p) > max(t, v) and level(p[v]) is not None]
    return out


def stamp(seconds):
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds") if seconds else None


def status(db):
    counts = {r[0]: r[1:] for r in db.execute("SELECT dataset, count(DISTINCT day), min(day), max(day) FROM raw GROUP BY 1")}
    out = {}
    for r in db.execute("SELECT * FROM sync"):
        n, first, last = counts.get(r["dataset"], (0, None, None))
        out[r["dataset"]] = {"last_ok": stamp(r["ok"]), "last_try": stamp(r["tried"]), "error": r["error"],
                             "days": n, "first_day": first, "last_day": last}
    return out


# ---------- commands ----------

def copied_key(service=KEYCHAIN):
    """The key on the clipboard, if it is one and it isn't the key already saved."""
    key = clean(clipboard())
    if not re.fullmatch(r"GCDC_[!#-\[\]-~]{20,500}", key):
        sys.exit("Your clipboard doesn't hold a Garmin key. Copy the key on Garmin's page, then run this again.")
    if key == load_key(service):
        sys.exit("Your clipboard still holds the key that is already saved here, not a new one.\n"
                 "Copy the new key on Garmin's page, then run this again. Nothing was changed.")
    return key


def enter_key(args):
    if args.clipboard:
        client = Client(copied_key())
        client.login()
        save_key(client.key)
        print("Garmin accepted the new key. It is saved in your Mac's Keychain.\n\nFirst sync:")
        return client
    print("Garmin key\n\n  1. Open %s\n  2. Create a key and copy it (Garmin shows it once).\n"
          "  3. Paste it here and press Return. Nothing will appear as you paste.\n" % KEY_PAGE)
    while True:
        key = read_hidden("Key: ")
        if not key:
            sys.exit("Nothing entered. Nothing was saved.")
        try:
            client = Client(key)
            client.login()
            break
        except GarminError as e:
            print("%s\nNothing was saved. Try again, or press Return on an empty line to stop.\n" % e)
    save_key(key)
    print("Garmin accepted the key. It is saved in your Mac's Keychain as \"%s\".\n\nFirst sync:" % KEYCHAIN)
    return client


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["key", "sync", "status"])
    p.add_argument("--remove", action="store_true", help="with key: delete the saved key")
    p.add_argument("--clipboard", action="store_true", help="with key: use the key you just copied")
    p.add_argument("--days", type=int, help="with sync: fetch the last N days again")
    p.add_argument("--db", default=str(DATA / "health.db"))
    args = p.parse_args()
    if args.days is not None and args.days < 1:
        p.error("--days must be 1 or more")
    if args.command == "key" and args.remove:
        print("Key removed from the Keychain." if remove_key() else "There was no saved key.")
        print("To cancel it at Garmin too, revoke it at " + KEY_PAGE)
        return
    try:
        if args.command == "status":
            print(json.dumps(dict(key_saved=load_key() is not None, datasets=status(connect(args.db))), indent=2))
            return
        if args.command == "key":
            client = enter_key(args)
        else:
            key = load_key()
            if not key:
                sys.exit("No Garmin key saved yet. Run: python3 garmin.py key")
            client = Client(key)
        failed = sync(connect(args.db), client, args.days, say=lambda text: print("  " + text, flush=True))
    except GarminError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
    print("Finished with problems." if failed else "Done.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
