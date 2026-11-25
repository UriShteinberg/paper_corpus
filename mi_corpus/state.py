"""SQLite state: every candidate paper and its status, so runs can stop and resume."""

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates (
  paper_id TEXT PRIMARY KEY,
  venue TEXT NOT NULL,
  year INTEGER,
  doi TEXT, pmid TEXT, pmcid TEXT, title TEXT,
  meta_json TEXT NOT NULL,
  eligible INTEGER NOT NULL,
  prefilter_reason TEXT,
  rank INTEGER,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | accepted | rejected | failed
  reason TEXT,
  parser TEXT,
  via TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_venue_rank ON candidates(venue, eligible, status, rank);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def upsert_candidate(self, pid, venue, year, meta, eligible, reason):
        cur = self.db.execute("SELECT status FROM candidates WHERE paper_id=?", (pid,)).fetchone()
        if cur is None:
            self.db.execute(
                "INSERT INTO candidates(paper_id, venue, year, doi, pmid, pmcid, title, meta_json, eligible,"
                " prefilter_reason, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (pid, venue, year, meta.get("doi"), meta.get("pmid"), meta.get("pmcid"), meta.get("title"),
                 json.dumps(meta, ensure_ascii=False), int(eligible), reason, now()))
            return True
        # refresh metadata, keep status
        self.db.execute("UPDATE candidates SET meta_json=?, year=?, eligible=?, prefilter_reason=? WHERE paper_id=?",
                        (json.dumps(meta, ensure_ascii=False), year, int(eligible), reason, pid))
        return False

    def set_ranks(self, ranks):
        self.db.executemany("UPDATE candidates SET rank=? WHERE paper_id=?", [(r, p) for p, r in ranks.items()])

    def eligible_ids(self, venue):
        return [(r["paper_id"], r["year"]) for r in self.db.execute(
            "SELECT paper_id, year FROM candidates WHERE venue=? AND eligible=1", (venue,))]

    def next_pending(self, venue):
        return self.db.execute(
            "SELECT * FROM candidates WHERE venue=? AND eligible=1 AND status='pending' ORDER BY rank LIMIT 1",
            (venue,)).fetchone()

    def set_status(self, pid, status, reason="", parser=None, via=None):
        self.db.execute("UPDATE candidates SET status=?, reason=?, parser=?, via=?, updated_at=? WHERE paper_id=?",
                        (status, reason, parser, via, now(), pid))
        self.db.commit()

    def count(self, venue=None, status=None, eligible=None):
        q, args = "SELECT COUNT(*) FROM candidates WHERE 1=1", []
        for col, val in (("venue", venue), ("status", status), ("eligible", eligible)):
            if val is not None:
                q += f" AND {col}=?"
                args.append(val)
        return self.db.execute(q, args).fetchone()[0]

    def reset_failed(self):
        n = self.db.execute("UPDATE candidates SET status='pending', reason=NULL WHERE status='failed'").rowcount
        self.db.commit()
        return n

    def rows(self, status):
        return self.db.execute("SELECT * FROM candidates WHERE status=? ORDER BY venue, rank", (status,)).fetchall()

    def summary(self):
        return self.db.execute(
            "SELECT venue, year, SUM(eligible) AS eligible, COUNT(*) AS found,"
            " SUM(status='accepted') AS accepted, SUM(status='rejected') AS rejected,"
            " SUM(status='failed') AS failed FROM candidates GROUP BY venue, year ORDER BY venue, year").fetchall()

    def commit(self):
        self.db.commit()
