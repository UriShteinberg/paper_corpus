"""The state database: one SQLite file (work/state.sqlite) with one row per candidate paper.

Every step reads and writes here, and each paper's outcome is committed the moment it is known. That is what
makes every command safe to stop (Ctrl+C, a sleeping laptop) and rerun: nothing is lost and nothing is redone.

Two columns decide a paper's fate, and they are set at different times:

    eligible  0 or 1. Set by `enumerate` from metadata alone (rules.prefilter); the reason for a 0 is in
              prefilter_reason. Only eligible papers are ever downloaded.
    status    'pending'  not processed (on an ineligible row this simply means "never touched")
              'accepted' text obtained and the text rules passed
              'rejected' text obtained, but the text rules said no (rules.postfilter); reason says why
              'failed'   no usable text could be obtained; reason says why

The schema is identical to mi_corpus v0.5, so an existing work/ folder can be used as it is.
"""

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
    """Current UTC time as an ISO string, e.g. '2026-12-02T10:15:00+00:00'."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    """Thin wrapper around the SQLite file. Rows come back as sqlite3.Row (usable like a dict)."""

    def __init__(self, path):
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def upsert_candidate(self, pid, venue, year, meta, eligible, reason):
        """Insert a new paper, or refresh a known paper's metadata. Returns True if the paper was new.

        A known paper's status is never touched: rerunning `enumerate` can't undo download work.
        """
        cur = self.db.execute("SELECT status FROM candidates WHERE paper_id=?", (pid,)).fetchone()
        if cur is None:
            self.db.execute(
                "INSERT INTO candidates(paper_id, venue, year, doi, pmid, pmcid, title, meta_json, eligible,"
                " prefilter_reason, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (pid, venue, year, meta.get("doi"), meta.get("pmid"), meta.get("pmcid"), meta.get("title"),
                 json.dumps(meta, ensure_ascii=False), int(eligible), reason, now()))
            return True
        self.db.execute("UPDATE candidates SET meta_json=?, year=?, eligible=?, prefilter_reason=? WHERE paper_id=?",
                        (json.dumps(meta, ensure_ascii=False), year, int(eligible), reason, pid))
        return False

    def set_ranks(self, ranks):
        """Store each paper's place in the download queue ({paper_id: rank})."""
        self.db.executemany("UPDATE candidates SET rank=? WHERE paper_id=?", [(r, p) for p, r in ranks.items()])

    def eligible_ids(self, venue):
        """[(paper_id, year)] for every eligible paper of a venue."""
        return [(r["paper_id"], r["year"]) for r in self.db.execute(
            "SELECT paper_id, year FROM candidates WHERE venue=? AND eligible=1", (venue,))]

    def next_pending(self, venue, exclude=()):
        """The next paper to download for a venue: eligible, still pending, lowest rank. None when done.

        `exclude`: paper IDs already being processed (parallel fetch), skipped here.
        """
        ex = list(exclude)
        q = "SELECT * FROM candidates WHERE venue=? AND eligible=1 AND status='pending'"
        if ex:
            q += f" AND paper_id NOT IN ({','.join('?' * len(ex))})"
        return self.db.execute(q + " ORDER BY rank LIMIT 1", (venue, *ex)).fetchone()

    def get(self, pid):
        """One row by paper_id, or None."""
        return self.db.execute("SELECT * FROM candidates WHERE paper_id=?", (pid,)).fetchone()

    def set_status(self, pid, status, reason="", parser=None, via=None):
        """Record a paper's outcome and commit immediately (this is what makes runs resumable)."""
        self.db.execute("UPDATE candidates SET status=?, reason=?, parser=?, via=?, updated_at=? WHERE paper_id=?",
                        (status, reason, parser, via, now(), pid))
        self.db.commit()

    def count(self, venue=None, status=None, eligible=None):
        """Count rows, optionally filtered by venue, status and/or eligible."""
        q, args = "SELECT COUNT(*) FROM candidates WHERE 1=1", []
        for col, val in (("venue", venue), ("status", status), ("eligible", eligible)):
            if val is not None:
                q += f" AND {col}=?"
                args.append(val)
        return self.db.execute(q, args).fetchone()[0]

    def reset_failed(self):
        """Put every failed paper back in the queue (`--retry-failed`). Returns how many."""
        n = self.db.execute("UPDATE candidates SET status='pending', reason=NULL WHERE status='failed'").rowcount
        self.db.commit()
        return n

    def rows(self, status):
        """All rows with a given status, ordered by venue then queue rank."""
        return self.db.execute("SELECT * FROM candidates WHERE status=? ORDER BY venue, rank", (status,)).fetchall()

    def summary(self):
        """Counts per venue and year, used by the `status` command."""
        return self.db.execute(
            "SELECT venue, year, SUM(eligible) AS eligible, COUNT(*) AS found,"
            " SUM(status='accepted') AS accepted, SUM(status='rejected') AS rejected,"
            " SUM(status='failed') AS failed FROM candidates GROUP BY venue, year ORDER BY venue, year").fetchall()

    def commit(self):
        self.db.commit()
