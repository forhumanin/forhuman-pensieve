"""What every agent's reader uses: reading new log lines, and saving what was found."""
from datetime import datetime

import calls
import linear
import worktime

FIELDS = ("input", "output", "cache_read", "cache_write")
UNREADABLE = (ValueError, KeyError, TypeError, AttributeError)  # what a damaged or unknown log line causes
# Copies of a request can appear in several files, some with zeroed counts. Keep the
# largest counts, and take folder and session from the copy with the smallest origin.
UPSERT = """
INSERT INTO usage VALUES (:id,:tool,:machine,:session,:model,:ts,:folder,:subagent,
                          :input,:output,:cache_read,:cache_write,:origin,0)
ON CONFLICT(id) DO UPDATE SET
  input=max(input,excluded.input), output=max(output,excluded.output),
  cache_read=max(cache_read,excluded.cache_read), cache_write=max(cache_write,excluded.cache_write),
  session =CASE WHEN excluded.origin<origin THEN excluded.session  ELSE session  END,
  ts      =CASE WHEN excluded.origin<origin THEN excluded.ts       ELSE ts       END,
  folder  =CASE WHEN excluded.origin<origin THEN excluded.folder   ELSE folder   END,
  subagent=CASE WHEN excluded.origin<origin THEN excluded.subagent ELSE subagent END,
  origin  =min(origin,excluded.origin)
"""


def new_lines(db, path):
    """(offset, line, keep) for each complete line added to a log since the last scan.

    keep holds the stamp and cwd remembered for this log. The caller updates them.
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        return
    seen = db.execute("SELECT * FROM files WHERE path=?", (str(path),)).fetchone()
    offset = seen["offset"] if seen and seen["inode"] == st.st_ino and seen["offset"] <= st.st_size else 0
    if offset == st.st_size and seen:
        return
    keep = dict(stamp=seen["stamp"], cwd=seen["cwd"]) if offset else dict(stamp=None, cwd=None)
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break  # still being written; read it next time
            yield offset, line, keep
            offset += len(line)
    db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
               (str(path), st.st_ino, offset, keep["stamp"], keep["cwd"]))


def age(path):
    st = path.stat()
    return getattr(st, "st_birthtime", st.st_ctime)


def moment(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def you_sent(db, id, ts, session, text, born=0):
    if text.strip():
        worktime.remember(db, id, ts, session, born)
        linear.remember(db, id, ts, session, linear.typed(text), born)


def agent_said(db, id, ts, session, text, born=0):
    linear.remember(db, id, ts, session, linear.said(text), born)


def agent_used(db, id, ts, session, tool, given, born=0):
    calls.remember(db, id, ts, session, tool, born)
    linear.remember(db, id, ts, session, linear.touched(tool, given), born)


def tool_answered(db, id, content):
    linear.answered(db, id, linear.plain(content))
