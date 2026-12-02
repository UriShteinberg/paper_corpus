"""`grobid-trial`: compare GROBID with PyMuPDF on a sample of already-downloaded PDFs. Changes nothing.

Why: before re-extracting thousands of PDF papers with GROBID (`reparse`), check on a few that GROBID really
gives better text: real section headings, no running headers, and no lost content.

What it does:
  1. Picks n papers whose PDF is in work/cache/pdf/ (accepted or rejected), spread over venues and over
     short (<= 2 pages) and full papers, in a fixed seeded order.
  2. Extracts each with PyMuPDF and with GROBID (GROBID requests run in parallel).
  3. Writes work/grobid_trial/<time>/:
        report.md        summary + one block per paper (headings found, start of both texts)
        comparison.csv   one row per paper with every metric below
        papers/<id>.pdf, <id>.pymupdf.md, <id>.grobid.md, <id>.tei.xml   to read the two versions side by side

Metrics per paper (both extractions):
  sections          number of sections; headed = sections with a heading
  words             body words (abstract excluded), the number min_words is compared with
  abstract_words    words in the abstract the extractor found (0 = it found none)
  references        references found
  boilerplate       short lines repeated 2+ times, or bare page numbers: a sign of running headers/footers
  kept_of_pymupdf   share of PyMuPDF's body words that also appear in GROBID's body (multiset overlap).
                    Near 1.0: GROBID kept the content. Clearly lower: GROBID dropped text (or PyMuPDF had a lot
                    of junk, which `boilerplate` helps tell apart)
  title_match       word overlap between GROBID's title and the metadata title (1.0 = same words)
  status_if_grobid  what postfilter would decide with GROBID's text (e.g. a paper falling under min_words)
"""

import csv
import json
import logging
import re
import shutil
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from statistics import median

from .core.pipeline import _rank_key, assemble
from .core.rules import effective_rules, page_count, postfilter
from .parsers import grobid, pymupdf_text

log = logging.getLogger(__name__)
_WORD = re.compile(r"[a-z0-9]+")


def _words(text):
    return _WORD.findall((text or "").lower())


def _boilerplate(body):
    """Count lines that look like page furniture: short lines repeated 2+ times, and bare page numbers."""
    lines = [ln.strip() for ln in re.split(r"\n+", body or "") if ln.strip()]
    short = Counter(ln for ln in lines if len(ln) <= 120)
    repeated = sum(c for ln, c in short.items() if c >= 2)
    page_numbers = sum(1 for ln in lines if re.fullmatch(r"\d{1,4}", ln))
    return repeated + page_numbers


def _overlap(a_words, b_words):
    """Share of b's words (counted with repeats) that also occur in a."""
    if not b_words:
        return None
    ca, cb = Counter(a_words), Counter(b_words)
    return sum(min(ca[w], n) for w, n in cb.items()) / sum(cb.values())


def _title_match(t1, t2):
    a, b = set(_words(t1)), set(_words(t2))
    return round(len(a & b) / len(a | b), 2) if a and b else None


def _pick(ctx, n, venues):
    """n papers with a cached PDF, round-robin over (venue, short/full) groups in a seeded order."""
    rows = ctx.state.db.execute(
        "SELECT * FROM candidates WHERE status IN ('accepted','rejected') AND parser IN ('pymupdf','pdf_only','grobid')"
    ).fetchall()
    groups = defaultdict(list)
    for r in rows:
        if venues and r["venue"] not in venues:
            continue
        if r["venue"] not in ctx.venues:
            continue
        if not (ctx.work / "cache/pdf" / f"{r['paper_id']}.pdf").exists():
            continue
        pages = page_count(json.loads(r["meta_json"]).get("pages") or "")
        kind = "short" if pages is not None and pages <= 2 else "full"
        groups[(r["venue"], kind)].append(r)
    seed = ctx.cfg.get("seed", 13)
    queues = [sorted(g, key=lambda r: _rank_key(f"trial{seed}", r["paper_id"])) for _, g in sorted(groups.items())]
    picked = []
    while len(picked) < n and any(queues):
        for q in queues:
            if q and len(picked) < n:
                picked.append(q.pop(0))
    return picked


def _measure(doc, rec, meta_title=None):
    body = "\n\n".join(s["text"] for s in rec["sections"] if s["text"])
    return {
        "sections": len(rec["sections"]),
        "headed": sum(1 for s in rec["sections"] if s["heading"]),
        "words": rec["n_words"],
        "abstract_words": len(_words(doc.get("abstract"))),
        "references": len(doc.get("references") or []),
        "boilerplate": _boilerplate(body),
        "title_match": _title_match(doc.get("title"), meta_title) if meta_title is not None else None,
    }


def run_trial(ctx, n=10, venues=None, workers=None):
    """Run the comparison and write the report. Returns the output folder, or None if GROBID isn't running."""
    gcfg = ctx.cfg.get("grobid") or {}
    if not grobid.alive(gcfg.get("url")):
        log.error("GROBID is not answering at %s. Start it first (docs/grobid_setup.md).", gcfg.get("url"))
        return None
    picked = _pick(ctx, n, set(venues or []))
    if not picked:
        log.error("No cached PDFs found in %s for these venues.", ctx.work / "cache/pdf")
        return None
    out = ctx.work / "grobid_trial" / datetime.now().strftime("%Y%m%d_%H%M%S")
    (out / "papers").mkdir(parents=True, exist_ok=True)
    url, timeout = gcfg["url"], int(gcfg.get("timeout", 180))
    log.info("Comparing %d papers; GROBID at %s", len(picked), url)

    def timed(pdf_bytes):
        t0 = time.monotonic()
        tei = grobid.process(url, pdf_bytes, timeout)
        return tei, time.monotonic() - t0
    # n is small (a trial), so holding these PDFs in memory is fine

    pdfs = {r["paper_id"]: (ctx.work / "cache/pdf" / f"{r['paper_id']}.pdf").read_bytes() for r in picked}
    with ThreadPoolExecutor(max_workers=int(workers or gcfg.get("workers", 4))) as ex:
        results = dict(zip(pdfs, ex.map(timed, pdfs.values())))

    rows, blocks = [], []
    for r in picked:
        pid, venue = r["paper_id"], ctx.venues[r["venue"]]
        meta = json.loads(r["meta_json"])
        pdf_bytes = pdfs[pid]
        shutil.copy(ctx.work / "cache/pdf" / f"{pid}.pdf", out / "papers" / f"{pid}.pdf")
        pm_doc = pymupdf_text.parse(pdf_bytes) or {"sections": [], "references": [], "abstract": "", "title": ""}
        pm = assemble(pid, r["venue"], r["year"], meta, venue, pm_doc, "pymupdf", r["via"])
        tei, secs = results[pid]
        gr_doc = grobid.parse(tei) if tei else None
        row = {"paper_id": pid, "venue": r["venue"], "year": r["year"], "pages": meta.get("pages"),
               "title": meta.get("title"), "status_now": r["status"], "grobid_seconds": round(secs, 1)}
        row.update({f"pymupdf_{k}": v for k, v in _measure(pm_doc, pm).items() if k != "title_match"})
        (out / "papers" / f"{pid}.pymupdf.md").write_text(pm["full_text"], encoding="utf-8")
        if gr_doc and gr_doc.get("sections"):
            (out / "papers" / f"{pid}.tei.xml").write_bytes(tei)
            gr = assemble(pid, r["venue"], r["year"], meta, venue, gr_doc, "grobid", r["via"])
            (out / "papers" / f"{pid}.grobid.md").write_text(gr["full_text"], encoding="utf-8")
            row.update({f"grobid_{k}": v for k, v in _measure(gr_doc, gr, meta.get("title")).items()})
            kept = _overlap(_words("\n".join(s["text"] for s in gr["sections"])),
                            _words("\n".join(s["text"] for s in pm["sections"])))
            row["kept_of_pymupdf"] = round(kept, 2) if kept is not None else None
            ok, reason = postfilter(gr, ctx.min_words(venue), effective_rules(ctx.cfg, venue))
            row["status_if_grobid"] = "accepted" if ok else f"rejected ({reason})"
            headings = [("  " * (s["level"] - 1)) + s["heading"] for s in gr["sections"] if s["heading"]]
        else:
            row["status_if_grobid"] = "grobid_failed"
            headings, gr = [], None
        rows.append(row)
        blocks.append(_paper_block(row, headings, pm["full_text"], gr["full_text"] if gr else ""))

    cols = list(dict.fromkeys(k for row in rows for k in row))
    with open(out / "comparison.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    (out / "report.md").write_text(_summary(rows) + "\n\n" + "\n\n".join(blocks) + "\n", encoding="utf-8")
    log.info("GROBID trial written to %s (open report.md)", out.resolve())
    return out


def _med(rows, key):
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(median(vals), 2) if vals else "-"


def _summary(rows):
    ok = [r for r in rows if r["status_if_grobid"] != "grobid_failed"]
    changed = [r for r in ok if (r["status_if_grobid"] == "accepted") != (r["status_now"] == "accepted")]
    lines = [
        "# GROBID trial", "",
        f"{len(rows)} papers, {len(ok)} processed by GROBID, {len(rows) - len(ok)} failed.", "",
        "| median per paper | PyMuPDF | GROBID |", "|---|---:|---:|",
        f"| sections | {_med(rows, 'pymupdf_sections')} | {_med(ok, 'grobid_sections')} |",
        f"| sections with a heading | {_med(rows, 'pymupdf_headed')} | {_med(ok, 'grobid_headed')} |",
        f"| body words | {_med(rows, 'pymupdf_words')} | {_med(ok, 'grobid_words')} |",
        f"| abstract words | {_med(rows, 'pymupdf_abstract_words')} | {_med(ok, 'grobid_abstract_words')} |",
        f"| references | {_med(rows, 'pymupdf_references')} | {_med(ok, 'grobid_references')} |",
        f"| boilerplate lines | {_med(rows, 'pymupdf_boilerplate')} | {_med(ok, 'grobid_boilerplate')} |",
        "",
        f"- Median share of PyMuPDF's words kept by GROBID: {_med(ok, 'kept_of_pymupdf')}",
        f"- Median title match with the metadata: {_med(ok, 'grobid_title_match')}",
        f"- Median GROBID time per paper: {_med(rows, 'grobid_seconds')} s",
        f"- Papers whose accept/reject decision would change: {len(changed)}"
        + (": " + ", ".join(f"{r['paper_id']} ({r['status_now']} -> {r['status_if_grobid']})" for r in changed)
           if changed else ""),
        "", "How to read this: docs/grobid_setup.md, section 'Reading the trial report'.",
    ]
    return "\n".join(lines)


def _paper_block(row, headings, pm_text, gr_text, n_chars=700):
    def cut(t):
        t = re.sub(r"\s+", " ", t or "").strip()
        return (t[:n_chars] + " ...") if len(t) > n_chars else t
    return "\n".join([
        f"## {row['title']}", "",
        f"`{row['paper_id']}` · {row['venue']} {row['year']} · pages {row['pages']} · now {row['status_now']} "
        f"· with GROBID: {row['status_if_grobid']} · {row['grobid_seconds']} s", "",
        f"- PyMuPDF: {row.get('pymupdf_sections')} sections ({row.get('pymupdf_headed')} headed), "
        f"{row.get('pymupdf_words')} words, {row.get('pymupdf_boilerplate')} boilerplate lines",
        f"- GROBID: {row.get('grobid_sections', '-')} sections ({row.get('grobid_headed', '-')} headed), "
        f"{row.get('grobid_words', '-')} words, {row.get('grobid_boilerplate', '-')} boilerplate lines, "
        f"kept {row.get('kept_of_pymupdf', '-')} of PyMuPDF's words", "",
        "GROBID headings:", "", "```", *(headings or ["(none)"]), "```", "",
        "PyMuPDF text starts:", "", "> " + cut(pm_text), "",
        "GROBID text starts:", "", "> " + (cut(gr_text) or "(no text)"),
    ])
