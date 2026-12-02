"""The pipeline steps. Nothing here knows about a specific website: every venue-specific decision comes from
config.yaml through the plugin registries (sources.REGISTRY, fulltext.REGISTRY, parsers).

    enumerate_candidates   list every paper per venue, decide eligibility from metadata, set the queue order
    fetch                  download + parse in queue order until the target is met (resumable)
    process_paper          one paper: walk the venue's full-text chain, parse, apply the text rules
    reparse                re-extract every PDF-based paper with GROBID (parallel requests)
    export                 write the dataset/ folder from the accepted papers
    status                 print counts per venue/year and the most common exclusion reasons
"""

import csv
import hashlib
import json
import logging
import math
import re
import shutil
import time
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from datetime import datetime, timezone

from tqdm import tqdm

from .. import fulltext, parsers, sources
from ..parsers import grobid
from ..sources import SearchIncomplete
from .records import meta_abstract
from .rules import effective_rules, postfilter, prefilter, record_year
from .util import paper_id_for

log = logging.getLogger(__name__)


# ================================================================= enumerate

def _rank_key(seed, pid):
    """A fixed pseudo-random sort key: the same seed and paper always give the same position."""
    return hashlib.sha1(f"{seed}:{pid}".encode()).hexdigest()


def assign_ranks(ctx):
    """Set the download order within each venue: a seeded shuffle per year, then one year at a time in turn.

    Example with 2020 = [A, B, C] and 2021 = [D, E] (already shuffled): A, D, B, E, C. A run stopped early is
    still spread across years, and raising the target later only extends the same order.
    """
    seed = ctx.cfg.get("seed", 13)
    weights = {int(k): float(v) for k, v in (ctx.cfg.get("year_weights") or {}).items()}
    ranks = {}
    for v in ctx.venues:
        by_year = defaultdict(list)
        for pid, year in ctx.state.eligible_ids(v):
            by_year[year].append(pid)
        if weights:
            ranks.update(_weighted_order(by_year, weights, seed))
            continue
        queues = [sorted(ids, key=lambda p: _rank_key(seed, p)) for _, ids in sorted(by_year.items())]
        r = 0
        while any(queues):
            for q in queues:
                if q:
                    ranks[q.pop(0)] = r
                    r += 1
    ctx.state.set_ranks(ranks)
    ctx.state.commit()


def _weighted_order(by_year, weights, seed):
    """Interleave years in proportion to `year_weights` (smooth weighted round-robin).

    With weights {2026: 3, 2025: 3, 2024: 3, 2023: 1, 2022: 1, 2021: 0.5, 2020: 0.5}, the start of the queue holds
    about 75% papers from 2024-2026, so a corpus stopped at its target is mostly recent. Years missing from the
    map get weight 1; a year with weight 0 comes only after all others are used up.
    """
    queues = {y: sorted(ids, key=lambda p: _rank_key(seed, p)) for y, ids in by_year.items()}
    w = {y: weights.get(y, 1.0) if y is not None else 1.0 for y in queues}
    credit = {y: 0.0 for y in queues}
    ranks, r = {}, 0
    while any(queues.values()):
        active = [y for y in queues if queues[y] and w[y] > 0] or [y for y in queues if queues[y]]
        total = sum(w[y] if w[y] > 0 else 1.0 for y in active)
        for y in active:
            credit[y] += w[y] if w[y] > 0 else 1.0
        best = max(active, key=lambda y: (credit[y], y or 0))
        ranks[queues[best].pop(0)] = r
        r += 1
        credit[best] -= total
    return ranks


def enumerate_candidates(ctx):
    """Step 1: store every candidate paper with its metadata and eligibility. Returns venues whose search was
    incomplete (they are left untouched; rerun `enumerate` for them)."""
    incomplete = []
    ctx.memo["listing_cache"] = {}   # sources may share results between venues within this pass only
    for key, v in ctx.venues.items():
        source = sources.REGISTRY[v["listing"]["source"]]
        rules = effective_rules(ctx.cfg, v)
        chain = fulltext.chain(v)
        new = kept = seen = 0
        try:
            metas = list(source.search(ctx, key, v, ctx.years))
        except SearchIncomplete as e:
            incomplete.append(key)
            log.error("%s: search INCOMPLETE (%s). Nothing changed for this venue; rerun `enumerate`.", key, e)
            continue
        for meta in metas:
            seen += 1
            if v.get("year_rule") == "volume_map" and record_year(meta, v) is None:
                continue  # another volume of a shared book series (another conference): not stored
            try:
                pid = paper_id_for(meta.get("doi"), meta.get("pmid"), meta.get("pmcid"),
                                   meta.get("source_id"), v["listing"]["source"])
            except ValueError:
                continue
            ok, reason, year = prefilter(meta, v, ctx.years, rules, chain)
            new += ctx.state.upsert_candidate(pid, key, year, meta, ok, reason)
            kept += ok
        ctx.state.commit()
        log.info("%-10s %5d records, %5d eligible (%d new)", key, seen, kept, new)
    assign_ranks(ctx)
    if incomplete:
        log.warning("Searches incomplete for: %s. Rerun `enumerate` (completed venues are kept).",
                    ", ".join(incomplete))
    return incomplete


# ================================================================= one paper

def process_paper(ctx, row, grobid_ok):
    """Download and parse one paper. Returns (status, reason, parser, via, doc).

    Walks the venue's `fulltext:` chain in order; the first fetcher that delivers wins. If every fetcher
    misses, the paper fails with the last reason (e.g. no_fulltext_xml, elsevier_unauthorized_403, no_pdf:...).
    """
    venue = ctx.venues[row["venue"]]
    meta = json.loads(row["meta_json"])
    last = "no_fulltext_source"
    for f in fulltext.chain(venue):
        ok, why = f.can_try(meta, venue)
        if not ok:
            last = why
            continue
        got = f.fetch(ctx, meta, venue)
        if isinstance(got, fulltext.Miss):
            last = got.reason
            continue
        if got.kind == "pdf":
            return process_pdf_bytes(ctx, row, got.content, grobid_ok, got.via, got.url)
        doc, parser, suffix = parsers.parse_xml_kind(got.kind, got.content)
        if ctx.cfg.get("keep_raw_cache", True):
            (ctx.work / "cache/xml" / f"{row['paper_id']}.{suffix}").write_bytes(got.content)
        if doc is None:
            return "failed", f"{parser}_parse_error", parser, got.via, None
        doc["source_url"] = got.url
        return finalize(ctx, row, meta, venue, doc, parser, got.via)
    return "failed", last, None, None, None


def process_pdf_bytes(ctx, row, pdf_bytes, grobid_ok, via, url=None, tei=None):
    """Parse a PDF (from a download, a volume split or the cache) and finish the paper."""
    meta = json.loads(row["meta_json"])
    venue = ctx.venues[row["venue"]]
    doc, parser = parsers.pdf_to_doc(ctx, row["paper_id"], pdf_bytes, grobid_ok, tei=tei,
                                     max_pages=venue.get("max_pdf_pages"))
    doc["source_url"] = url
    return finalize(ctx, row, meta, venue, doc, parser, via)


APPENDIX_HEADING = re.compile(
    r"^(appendix|appendices|supplementary|supplemental|technical appendix|additional (results|experiments)|"
    r"(neurips |iclr |icml )?(paper )?checklist|reproducibility checklist|broader impacts? statement)\b", re.I)


def cut_appendix(sections):
    """Drop everything from the first appendix section on: a heading such as 'Appendix', 'Supplementary
    material' or 'NeurIPS Paper Checklist', or a GROBID section number starting with a letter ('A', 'B.2').
    Never cuts the first two sections. Returns (kept_sections, n_dropped)."""
    for i, sec in enumerate(sections):
        if i < 2:
            continue
        if APPENDIX_HEADING.match(sec.get("heading") or "") or re.match(r"^[A-H](\.\d+)*$", sec.get("number") or ""):
            return sections[:i], len(sections) - i
    return sections, 0


def finalize(ctx, row, meta, venue, doc, parser, via):
    """Build the standard record, apply the text rules, save work/parsed/<pid>.json. Returns the 5-tuple."""
    pid = row["paper_id"]
    dropped = 0
    if venue.get("main_text_only") and doc.get("sections"):
        doc["sections"], dropped = cut_appendix(doc["sections"])
    doc = assemble(pid, row["venue"], row["year"], meta, venue, doc, parser, via)
    if dropped:
        doc["appendix_sections_dropped"] = dropped
    if parser == "pdf_only":
        doc["pdf_path"] = f"pdf_fallback/{pid}.pdf"
        ok, reason = True, ""
    else:
        ok, reason = postfilter(doc, ctx.min_words(venue), effective_rules(ctx.cfg, venue))
    (ctx.work / "parsed" / f"{pid}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return ("accepted" if ok else "rejected"), reason, parser, via, doc


def assemble(pid, venue_key, year, meta, venue, doc, parser, via):
    """Merge listing metadata (META) and parsed text (DOC) into the exported record.

    full_text = "## Abstract" + abstract + every section as "## Heading" + text. n_words counts the body only
    (abstract excluded); it is what min_words is compared with.
    """
    sections = doc.get("sections") or []
    body = "\n\n".join((f"## {s['heading']}\n\n{s['text']}" if s["heading"] else s["text"]).strip()
                       for s in sections if s["text"] or s["heading"])
    # For PDF text the official abstract from the listing is more reliable than the one read from the PDF
    # (GROBID sometimes keeps only part of it). The extracted one is kept for checks (validate).
    extracted_abstract = doc.get("abstract") or ""
    if parser in ("grobid", "pymupdf", "pdf_only") and meta_abstract(meta):
        abstract = meta_abstract(meta)
    else:
        abstract = extracted_abstract or meta_abstract(meta)
    full = f"## Abstract\n\n{abstract}\n\n{body}".strip() if abstract else body
    return {
        "paper_id": pid,
        "venue": venue_key,
        "venue_name": venue["name"],
        "year": year,
        "doi": meta.get("doi"), "pmid": meta.get("pmid"), "pmcid": meta.get("pmcid"),
        "title": (meta.get("title") or doc.get("title")) if parser in ("grobid", "pymupdf", "pdf_only")
        else (doc.get("title") or meta.get("title")),
        "title_extracted": doc.get("title") or "",
        "authors": meta.get("authors"),
        "journal": meta.get("journal"), "volume": meta.get("volume"), "issue": meta.get("issue"),
        "pages": meta.get("pages"), "first_publication_date": meta.get("first_publication_date"),
        "article_type": doc.get("article_type"), "subjects": doc.get("subjects", []),
        "pub_types": meta.get("pub_types"),
        "keywords": doc.get("keywords") or meta.get("keywords"), "mesh": meta.get("mesh"),
        "license": meta.get("license") or doc.get("license_url"),
        "is_open_access": meta.get("is_open_access"), "cited_by_count": meta.get("cited_by_count"),
        "source_url": doc.get("source_url"), "retrieved_via": via, "parser": parser,
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "abstract": abstract,
        "abstract_extracted": extracted_abstract,
        "sections": sections,
        "full_text": full,
        "references": doc.get("references", []),
        "n_words": len(body.split()),
    }


# ================================================================= fetch

def grobid_status(ctx):
    """Is a GROBID server reachable at grobid.url? Logs the answer."""
    ok = grobid.alive((ctx.cfg.get("grobid") or {}).get("url"))
    log.info("GROBID %s", "available" if ok else "not running -> PDFs parsed with PyMuPDF")
    return ok


def fetch(ctx, target=None):
    """Step 2: download papers in queue order until `target` are accepted (default: target_total).

    Balancing ("water-filling"): each round, every open venue may fill up to the same level,
        level = ceil((target - accepted in closed venues) / number of open venues),
    so a small venue that runs out hands its share to the others. A venue is closed when it has no pending
    papers left (exhausted) or after max_failures_before_drop failures with zero successes (dropped).
    Any unexpected error on one paper is recorded as failed and the run goes on.
    """
    target = int(target or ctx.cfg["target_total"])
    grobid_ok = grobid_status(ctx)
    if ctx.cfg.get("require_grobid") and not grobid_ok:
        raise SystemExit("GROBID is not running, and this config says require_grobid: true. Start it first "
                         "(docs/grobid_setup.md, step 'Start GROBID'), wait for 'Started', then rerun.")
    log.info("Bright Data fallback %s", "enabled" if ctx.http.unlocker_enabled else "disabled (no env vars)")
    workers = int(ctx.cfg.get("fetch_workers", 1))
    if workers > 1:
        return _fetch_parallel(ctx, target, grobid_ok, workers)
    venues = list(ctx.venues)
    acc = {v: ctx.state.count(v, "accepted") for v in venues}
    fails = Counter()
    dropped, exhausted = set(), set()
    max_fail = int(ctx.cfg.get("max_failures_before_drop", 25))
    bar = tqdm(total=target, initial=min(sum(acc.values()), target), desc="papers", unit="paper")

    while sum(acc.values()) < target:
        open_v = [v for v in venues if v not in dropped and v not in exhausted]
        if not open_v:
            log.warning("All venues exhausted at %d/%d papers", sum(acc.values()), target)
            break
        closed_total = sum(acc[v] for v in venues if v not in open_v)
        level = math.ceil((target - closed_total) / len(open_v))
        for v in open_v:
            if sum(acc.values()) >= target:
                break
            if acc[v] >= level:
                continue
            row = ctx.state.next_pending(v)
            if row is None:
                exhausted.add(v)
                log.info("%s: no more eligible candidates (%d accepted)", v, acc[v])
                continue
            t0 = time.monotonic()
            try:
                status, reason, parser, via, _ = process_paper(ctx, row, grobid_ok)
            except Exception as e:  # keep the run alive; record and move on
                log.exception("Error processing %s", row["paper_id"])
                status, reason, parser, via = "failed", f"exception:{type(e).__name__}", None, None
            ctx.state.set_status(row["paper_id"], status, reason, parser, via)
            log.debug("%s %s %s %s (%.1fs, via=%s)", v, row["paper_id"], status, reason,
                      time.monotonic() - t0, via)
            if status == "accepted":
                acc[v] += 1
                bar.update(1)
            elif status == "failed":
                fails[v] += 1
                if fails[v] >= max_fail and acc[v] == 0:
                    dropped.add(v)
                    log.warning("Dropping %s for this run: %d failures, 0 successes (see log for reasons)",
                                v, fails[v])
    bar.close()
    log.info("Accepted per venue: %s", dict(acc))
    log.info("Bright Data unlocker requests this run: %d", ctx.http.unlocker_calls)


def _fetch_parallel(ctx, target, grobid_ok, workers):
    """`fetch` with several papers in flight at once (config: fetch_workers > 1).

    Worker threads download and parse; the main thread chooses the next papers (same water-filling balance as
    the sequential fetch, counting papers in flight) and writes every outcome to the database. Requests to the
    same website still go out one at a time at its rate limit (core/http.py); different websites and GROBID
    work in parallel. Ctrl+C stops cleanly: finished papers are saved, papers in flight stay pending.
    """
    venues = list(ctx.venues)
    acc = {v: ctx.state.count(v, "accepted") for v in venues}
    fails = Counter()
    dropped, exhausted = set(), set()
    max_fail = int(ctx.cfg.get("max_failures_before_drop", 25))
    inflight = {}                 # future -> row
    per_venue = Counter()         # papers in flight per venue
    bar = tqdm(total=target, initial=min(sum(acc.values()), target), desc="papers", unit="paper")

    def work(row):
        try:
            return process_paper(ctx, row, grobid_ok)
        except Exception as e:  # keep the run alive; record and move on
            log.exception("Error processing %s", row["paper_id"])
            return "failed", f"exception:{type(e).__name__}", None, None, None

    def record(fut):
        row = inflight.pop(fut)
        v = row["venue"]
        per_venue[v] -= 1
        status, reason, parser, via, _ = fut.result()
        ctx.state.set_status(row["paper_id"], status, reason, parser, via)
        log.debug("%s %s %s %s (via=%s)", v, row["paper_id"], status, reason, via)
        if status == "accepted":
            acc[v] += 1
            bar.update(1)
        elif status == "failed":
            fails[v] += 1
            if fails[v] >= max_fail and acc[v] == 0 and v not in dropped:
                dropped.add(v)
                log.warning("Dropping %s for this run: %d failures, 0 successes (see log for reasons)", v, fails[v])

    ex = ThreadPoolExecutor(max_workers=workers)
    try:
        while True:
            while len(inflight) < 2 * workers and sum(acc.values()) + len(inflight) < target:
                open_v = [v for v in venues if v not in dropped and v not in exhausted]
                if not open_v:
                    break
                closed_total = sum(acc[v] for v in venues if v not in open_v)
                level = math.ceil((target - closed_total) / len(open_v))
                below = [v for v in open_v if acc[v] + per_venue[v] < level]
                if not below:
                    break
                v = min(below, key=lambda x: acc[x] + per_venue[x])
                busy = [r["paper_id"] for r in inflight.values() if r["venue"] == v]
                row = ctx.state.next_pending(v, exclude=busy)
                if row is None:
                    exhausted.add(v)
                    log.info("%s: no more eligible candidates (%d accepted)", v, acc[v])
                    continue
                inflight[ex.submit(work, row)] = row
                per_venue[v] += 1
            if not inflight:
                if sum(acc.values()) < target:
                    log.warning("All venues exhausted at %d/%d papers", sum(acc.values()), target)
                break
            done, _ = wait(list(inflight), return_when=FIRST_COMPLETED)
            for fut in done:
                record(fut)
    except KeyboardInterrupt:
        log.warning("Stopped. Finished papers are saved; papers in flight stay pending. Rerun `fetch` to continue.")
        ex.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        ex.shutdown(wait=True)
        bar.close()
    log.info("Accepted per venue: %s", dict(acc))
    log.info("Bright Data unlocker requests this run: %d", ctx.http.unlocker_calls)


# ================================================================= reparse

def reparse(ctx, workers=None, only_ids=None):
    """Re-extract every PDF-based paper with GROBID, from the cached PDFs.

    Papers parsed with PyMuPDF (or kept as pdf_only) are sent to GROBID. Papers already parsed with GROBID are
    re-read from their cached TEI (work/cache/tei/) without calling GROBID again, so improvements to the TEI
    reader reach them too.

    Needs a running GROBID server. GROBID requests run in parallel (`grobid.workers`, default 4); parsing and
    database writes stay in the main thread. Papers can change status (e.g. accepted -> rejected if GROBID
    finds fewer body words than min_words); the log summarises every change. Returns that summary.
    """
    if not grobid_status(ctx):
        log.error("Start GROBID first (see docs/grobid_setup.md), then rerun `reparse`.")
        return None
    gcfg = ctx.cfg.get("grobid") or {}
    workers = int(workers or gcfg.get("workers", 4))
    rows = ctx.state.db.execute(
        "SELECT * FROM candidates WHERE parser IN ('pymupdf','pdf_only','grobid') AND status IN ('accepted','rejected')"
    ).fetchall()
    if only_ids:
        rows = [r for r in rows if r["paper_id"] in set(only_ids)]
    changed = Counter()
    todo = []
    for r in rows:
        path = ctx.work / "cache/pdf" / f"{r['paper_id']}.pdf"
        tei_path = ctx.work / "cache/tei" / f"{r['paper_id']}.tei.xml"
        if path.exists() or (r["parser"] == "grobid" and tei_path.exists()):
            todo.append((r, path))
        else:
            changed["no_cached_pdf"] += 1
    url, timeout = gcfg["url"], int(gcfg.get("timeout", 180))

    def ask_grobid(path, row):       # runs in a worker thread; reads the PDF only when its turn comes
        cached = ctx.work / "cache/tei" / f"{row['paper_id']}.tei.xml"
        if row["parser"] == "grobid" and cached.exists():
            return cached.read_bytes()
        return grobid.process(url, path.read_bytes(), timeout)

    ex = ThreadPoolExecutor(max_workers=workers)
    try:
        futs = {ex.submit(ask_grobid, path, r): (r, path) for r, path in todo}
        for fut in tqdm(as_completed(futs), total=len(futs), desc="reparse", unit="paper"):
            r, path = futs[fut]
            tei = fut.result()
            if not tei:
                changed["grobid_failed_kept_as_is"] += 1
                continue
            old = ctx.work / "parsed" / f"{r['paper_id']}.json"
            url_before = json.loads(old.read_text(encoding="utf-8")).get("source_url") if old.exists() else None
            pdf_bytes = path.read_bytes() if path.exists() else b""
            status, reason, parser, _, _ = process_pdf_bytes(ctx, r, pdf_bytes, True, r["via"],
                                                            url_before, tei=tei)
            ctx.state.set_status(r["paper_id"], status, reason, parser, r["via"])
            changed[f"{r['status']}->{status} ({parser})"] += 1
    except KeyboardInterrupt:
        log.warning("Stopped. Papers finished so far are saved; run `reparse` again to continue.")
        ex.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        ex.shutdown(wait=True)
    log.info("Reparse results: %s", dict(changed))
    return changed


def reparse_xml(ctx):
    """Re-parse every XML-based paper (parser jats or elsevier) from work/cache/xml/, offline and fast.

    Use after a parser fix. Papers can change status (the text rules run again). Returns a summary Counter.
    """
    rows = ctx.state.db.execute(
        "SELECT * FROM candidates WHERE parser IN ('jats','elsevier') AND status IN ('accepted','rejected')").fetchall()
    changed = Counter()
    for r in tqdm(rows, desc="reparse xml", unit="paper"):
        kind, suffix = ("jats", "xml") if r["parser"] == "jats" else ("elsevier_xml", "elsevier.xml")
        path = ctx.work / "cache/xml" / f"{r['paper_id']}.{suffix}"
        if not path.exists():
            changed["no_cached_xml"] += 1
            continue
        doc, parser, _ = parsers.parse_xml_kind(kind, path.read_bytes())
        if doc is None:
            changed["parse_error_kept_as_is"] += 1
            continue
        old = ctx.work / "parsed" / f"{r['paper_id']}.json"
        doc["source_url"] = json.loads(old.read_text(encoding="utf-8")).get("source_url") if old.exists() else None
        venue = ctx.venues.get(r["venue"])
        if venue is None:
            changed["venue_not_enabled"] += 1
            continue
        status, reason, parser, _, _ = finalize(ctx, r, json.loads(r["meta_json"]), venue, doc, parser, r["via"])
        ctx.state.set_status(r["paper_id"], status, reason, parser, r["via"])
        changed[f"{r['status']}->{status} ({parser})"] += 1
    log.info("XML reparse results: %s", dict(changed))
    return changed


# ================================================================= export

META_COLS = ["paper_id", "venue", "venue_name", "year", "doi", "pmid", "pmcid", "title", "authors", "journal",
             "volume", "issue", "pages", "first_publication_date", "article_type", "subjects", "pub_types",
             "keywords", "mesh", "license", "is_open_access", "cited_by_count", "source_url", "retrieved_via",
             "parser", "retrieved_at", "n_words", "n_references", "text_path"]
PROV_COLS = ["paper_id", "venue", "year", "doi", "pmid", "pmcid", "title", "eligible", "prefilter_reason",
             "status", "reason", "parser", "via", "updated_at"]
AUDIT_COLS = ["paper_id", "venue", "year", "title", "doi", "text_path",
              "is_original_research (y/n)", "text_clean (y/n)", "notes"]


def _join(items):
    """List -> 'a; b; c' for CSV cells (empty entries skipped)."""
    return "; ".join(str(x) for x in (items or []) if x)


def _md(doc):
    """The readable Markdown file for one paper: title, venue, IDs, authors, full text, references."""
    head = [f"# {doc['title']}", "",
            f"*{doc['venue_name']} {doc['year']}*  ",
            f"DOI: {doc.get('doi') or '-'} | PMID: {doc.get('pmid') or '-'} | PMCID: {doc.get('pmcid') or '-'}  ",
            f"Authors: {_join(doc.get('authors'))}", "", doc["full_text"]]
    if doc.get("references"):
        head += ["", "## References", ""] + [f"{i}. {r}" for i, r in enumerate(doc["references"], 1)]
    return "\n".join(head) + "\n"


def export(ctx):
    """Step 3: write dataset/ from the accepted papers' parsed JSON (work/parsed/). Safe to rerun any time."""
    out = ctx.out
    out.mkdir(parents=True, exist_ok=True)
    rows = ctx.state.rows("accepted")
    counts, parsers_used = Counter(), Counter()
    with open(out / "papers.jsonl", "w", encoding="utf-8") as fj, \
            open(out / "metadata.csv", "w", encoding="utf-8", newline="") as fc:
        w = csv.DictWriter(fc, fieldnames=META_COLS, extrasaction="ignore")
        w.writeheader()
        for row in tqdm(rows, desc="export", unit="paper"):
            p = ctx.work / "parsed" / f"{row['paper_id']}.json"
            if not p.exists():
                continue
            doc = json.loads(p.read_text(encoding="utf-8"))
            rel = f"text/{doc['venue']}/{doc['paper_id']}.md"
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            (out / rel).write_text(_md(doc), encoding="utf-8")
            if doc.get("parser") == "pdf_only":
                (out / "pdf_fallback").mkdir(exist_ok=True)
                shutil.copy(ctx.work / "cache/pdf" / f"{doc['paper_id']}.pdf", out / doc["pdf_path"])
            doc["text_path"] = rel
            fj.write(json.dumps(doc, ensure_ascii=False) + "\n")
            flat = dict(doc)
            flat["n_references"] = len(doc.get("references") or [])
            for k in ("authors", "subjects", "pub_types", "keywords", "mesh"):
                flat[k] = _join(doc.get(k))
            w.writerow(flat)
            counts[(doc["venue"], doc["year"])] += 1
            parsers_used[doc["parser"]] += 1
    _write_provenance(ctx, rows)
    _write_card(ctx, counts, parsers_used)
    log.info("Exported %d papers to %s", sum(counts.values()), out.resolve())


def _write_provenance(ctx, accepted_rows, audit_n=30):
    """provenance/candidates.csv: every candidate and its fate. audit_sample.csv: papers for a hand check,
    taken round-robin over venues in a seeded order."""
    pdir = ctx.out / "provenance"
    pdir.mkdir(exist_ok=True)
    with open(pdir / "candidates.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(PROV_COLS)
        for r in ctx.state.db.execute(f"SELECT {', '.join(PROV_COLS)} FROM candidates ORDER BY venue, year"):
            w.writerow(list(r))
    audit_n = int(ctx.cfg.get("audit_sample_size", audit_n))
    seed = ctx.cfg.get("seed", 13)
    by_v = defaultdict(list)
    for r in accepted_rows:
        by_v[r["venue"]].append(r)
    queues = [sorted(v, key=lambda r: _rank_key(f"audit{seed}", r["paper_id"])) for _, v in sorted(by_v.items())]
    sample = []
    while len(sample) < audit_n and any(queues):
        for q in queues:
            if q and len(sample) < audit_n:
                sample.append(q.pop(0))
    with open(pdir / "audit_sample.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(AUDIT_COLS)
        for r in sample:
            w.writerow([r["paper_id"], r["venue"], r["year"], r["title"], r["doi"],
                        f"text/{r['venue']}/{r['paper_id']}.md", "", "", ""])


def _write_card(ctx, counts, parsers_used):
    """dataset/README.md: counts per venue and year, parsers used, file list."""
    corpus = ctx.cfg.get("corpus") or {}
    years = sorted({y for _, y in counts})
    lines = [f"# {corpus.get('name', 'Paper corpus')}", "",
             f"Built {datetime.now():%Y-%m-%d} with paper_corpus, {ctx.years[0]}–{ctx.years[1]}. "
             + corpus.get("description", ""), "",
             "Text only: figures, tables and display formulas are removed. "
             "Licenses vary per paper (see `license`); for lab research use, do not redistribute publicly.", "",
             "| venue | " + " | ".join(map(str, years)) + " | total |",
             "|---|" + "---|" * (len(years) + 1)]
    for v in ctx.venues:
        row = [counts.get((v, y), 0) for y in years]
        lines.append(f"| {v} | " + " | ".join(map(str, row)) + f" | {sum(row)} |")
    lines += ["", "Parsers: " + ", ".join(f"{k}={n}" for k, n in parsers_used.items()), "",
              "## Files", "- `papers.jsonl`: one JSON record per paper (metadata, abstract, sections, full_text, references)",
              "- `metadata.csv`: metadata only, one row per paper",
              "- `text/<venue>/<paper_id>.md`: readable full text",
              "- `pdf_fallback/`: PDFs only for papers whose text could not be extracted",
              "- `provenance/candidates.csv`: every paper considered, with why it was kept, excluded or failed",
              "- `provenance/audit_sample.csv`: papers across venues for a hand check of the filters and text", ""]
    (ctx.out / "README.md").write_text("\n".join(lines), encoding="utf-8")


# ================================================================= status

def status(ctx):
    """Print found / eligible / accepted / rejected / failed per venue and year, plus the top reasons."""
    print(f"{'venue':<12} {'year':>5} {'found':>6} {'eligible':>8} {'accepted':>8} {'rejected':>8} {'failed':>7}")
    for r in ctx.state.summary():
        print(f"{r['venue']:<12} {str(r['year']):>5} {r['found']:>6} {r['eligible'] or 0:>8} "
              f"{r['accepted'] or 0:>8} {r['rejected'] or 0:>8} {r['failed'] or 0:>7}")
    print(f"\nTotal accepted: {ctx.state.count(status='accepted')}")
    y0, y1 = ctx.years
    pre = ctx.state.db.execute(
        "SELECT venue, prefilter_reason, COUNT(*) n FROM candidates WHERE eligible=0 AND year BETWEEN ? AND ?"
        " GROUP BY venue, prefilter_reason ORDER BY venue, n DESC", (y0, y1)).fetchall()
    if pre:
        print("\nExcluded before download (metadata rules):")
        for r in pre:
            print(f"  {r['venue']:<12} {r['n']:>5}  {r['prefilter_reason']}")
    reasons = ctx.state.db.execute(
        "SELECT venue, status, reason, COUNT(*) n FROM candidates WHERE status IN ('rejected','failed')"
        " GROUP BY venue, status, reason ORDER BY n DESC LIMIT 25").fetchall()
    if reasons:
        print("\nTop rejection/failure reasons:")
        for r in reasons:
            print(f"  {r['venue']:<12} {r['status']:<8} {r['n']:>5}  {r['reason']}")
