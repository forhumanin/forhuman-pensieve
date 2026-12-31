"""T3 Code: a database, ~/.t3/userdata/statev2.sqlite"""
import json
import sqlite3
from pathlib import Path

NAME = "T3 Code"
LOGS = ".t3/userdata/statev2.sqlite"


def scan(db, path, machine):
    """T3 Code runs other agents, whose own logs are counted already. Only note which sessions are its own."""
    if not Path(path).exists():
        return
    src = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=10)
    try:
        for (payload,) in src.execute("SELECT payload_json FROM orchestration_v2_projection_provider_threads").fetchall():
            native = (json.loads(payload).get("nativeThreadRef") or {}).get("nativeId")
            if native:
                db.execute("INSERT OR IGNORE INTO t3 VALUES (?)", (native,))
    finally:
        src.close()
