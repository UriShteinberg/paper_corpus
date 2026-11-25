"""Steps: enumerate (metadata) -> fetch (full text, until the target is met) -> export (dataset)."""

import csv
import hashlib
import json
import logging
import math
import shutil
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from tqdm import tqdm

import time

from . import elsevier, europepmc, jats, ncbi, pdf  # noqa: E402
from .filters import postfilter, prefilter, record_year
from .http import Http
from .state import State
from .util import paper_id_for

log = logging.getLogger(__name__)


class Ctx:
    def __init__(self, cfg):
        self.cfg = cfg
        self.work = Path(cfg["paths"]["work_dir"])
        self.out = Path(cfg["paths"]["dataset_dir"])
        for sub in ("cache/xml", "cache/pdf", "cache/tei", "parsed", "logs"):
            (self.work / sub).mkdir(parents=True, exist_ok=True)
        self.state = State(self.work / "state.sqlite")
        self.http = Http(cfg["contact_email"], cfg.get("rate_limits"),
                         brightdata_max=(cfg.get("brightdata") or {}).get("max_requests_per_run", 3000))
        self.years = tuple(cfg["years"])
        self.venues = {k: v for k, v in cfg["venues"].items() if v.get("enabled", True)}


# ---------------------------------------------------------------- enumerate

def _rank_key(seed, pid):
    return hashlib.sha1(f"{seed}:{pid}".encode()).hexdigest()


def assign_ranks(ctx):
    """Deterministic order per venue: shuffle by seed, then round-robin across years."""
    seed = ctx.cfg.get("seed", 13)
    ranks = {}
    for v in ctx.venues:
        by_year = defaultdict(list)
        for pid, year in ctx.state.eligible_ids(v):
            by_year[year].append(pid)
        queues = [sorted(ids, key=lambda p: _rank_key(seed, p)) for _, ids in sorted(by_year.items())]
        r = 0
        while any(queues):
            for q in queues:
                if q:
                    ranks[q.pop(0)] = r
                    r += 1
    ctx.state.set_ranks(ranks)
    ctx.state.commit()


def enumerate_candidates(ctx):
    cache = {}
    incomplete = []
    for key, v in ctx.venues.items():
        y0, y1 = ctx.years
        query = f"({v['query']}) AND (PUB_YEAR:[{y0} TO {y1 + 1}])"
        if query not in cache:
            try:
                cache[query] = list(europepmc.search_all(ctx.http, query, desc=f"search {key}"))
            except europepmc.SearchIncomplete as e:
                incomplete.append(key)
                log.error("%s: search INCOMPLETE (%s). Nothing changed for this venue; rerun `enumerate`.", key, e)
                continue
        new = kept = 0
        for rec in cache[query]:
            meta = europepmc.normalize(rec)
            if v.get("year_rule") == "volume_map" and record_year(meta, v) is None:
                continue  # another volume of the book series (other conferences)
            try:
                pid = paper_id_for(meta["doi"], meta["pmid"], meta["pmcid"])
            except ValueError:
                continue
            ok, reason, year = prefilter(meta, v, ctx.years)
            new += ctx.state.upsert_candidate(pid, key, year, meta, ok, reason)
            kept += ok
        ctx.state.commit()
        log.info("%-10s %5d records, %5d eligible (%d new)", key, len(cache[query]), kept, new)
    assign_ranks(ctx)
    if incomplete:
        log.warning("Searches incomplete for: %s. Rerun `enumerate` (completed venues are kept).",
                    ", ".join(incomplete))
    return incomplete


# ---------------------------------------------------------------- fetch

def _process(ctx, row, grobid_ok):
    pid, venue = row["paper_id"], ctx.venues[row["venue"]]
    meta = json.loads(row["meta_json"])
    keep = ctx.cfg.get("keep_raw_cache", True)
    via, parser, doc = None, None, None

    if venue["route"] == "pmc":
        xml, via = None, None
        if meta.get("pmcid") and meta.get("is_open_access"):
            xml, via = ncbi.pmc_xml(ctx.http, meta["pmcid"], ctx.cfg["contact_email"]), "ncbi_efetch"
            if xml is None:
                xml, via = europepmc.fulltext_xml(ctx.http, meta["pmcid"]), "europepmc"
        if xml is not None:
            if keep:
                (ctx.work / "cache/xml" / f"{pid}.xml").write_bytes(xml)
            doc, parser = jats.parse_jats(xml), "jats"
        elif venue.get("fallback") == "elsevier" and meta.get("doi"):
            xml, why = elsevier.fetch(ctx.http, meta["doi"])
            if xml is None:
                return "failed", why, None, None, None
            if keep:
                (ctx.work / "cache/xml" / f"{pid}.elsevier.xml").write_bytes(xml)
            doc, parser, via = elsevier.parse(xml), "elsevier", "elsevier_api"
        else:
            return "failed", "no_fulltext_xml", None, None, None
        if doc is None:
            return "failed", f"{parser}_parse_error", parser, via, None
    else:
        pdf_bytes, url, via = pdf.get_pdf(ctx.http, meta["doi"], ctx.cfg["contact_email"])
        if pdf_bytes is None:
            return "failed", f"no_pdf:{via}", None, None, None
        return process_pdf_bytes(ctx, row, pdf_bytes, grobid_ok, via, url)

    return _finalize(ctx, row, meta, venue, doc, parser, via)


def doc_from_pdf(ctx, pid, pdf_bytes, grobid_ok):
    """PDF bytes -> (doc, parser). GROBID first if running, then PyMuPDF; 'pdf_only' if both fail."""
    keep = ctx.cfg.get("keep_raw_cache", True)
    (ctx.work / "cache/pdf" / f"{pid}.pdf").write_bytes(pdf_bytes)   # always kept: reparse needs it
    doc, parser = None, None
    if grobid_ok:
        tei = pdf.grobid_tei(ctx.http, ctx.cfg["grobid"]["url"], pdf_bytes)
        if tei:
            if keep:
                (ctx.work / "cache/tei" / f"{pid}.tei.xml").write_bytes(tei)
            doc, parser = pdf.parse_grobid_tei(tei), "grobid"
    if not doc or not doc.get("sections"):
        doc, parser = pdf.parse_pdf_pymupdf(pdf_bytes), "pymupdf"
    if not doc or not doc.get("sections"):
        doc, parser = {"sections": [], "references": [], "abstract": "", "title": ""}, "pdf_only"
    return doc, parser


def process_pdf_bytes(ctx, row, pdf_bytes, grobid_ok, via, url=None):
    meta = json.loads(row["meta_json"])
    doc, parser = doc_from_pdf(ctx, row["paper_id"], pdf_bytes, grobid_ok)
    doc["source_url"] = url
    return _finalize(ctx, row, meta, ctx.venues[row["venue"]], doc, parser, via)


def _finalize(ctx, row, meta, venue, doc, parser, via):
    pid = row["paper_id"]
    doc = _assemble(pid, row["venue"], row["year"], meta, venue, doc, parser, via)
    if parser == "pdf_only":
        doc["pdf_path"] = f"pdf_fallback/{pid}.pdf"
        ok, reason = True, ""
    else:
        ok, reason = postfilter(doc, venue.get("min_words", ctx.cfg.get("min_words", 800)))
    status = "accepted" if ok else "rejected"
    (ctx.work / "parsed" / f"{pid}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return status, reason, parser, via, doc


def grobid_status(ctx):
    grobid_url = (ctx.cfg.get("grobid") or {}).get("url")
    ok = bool(grobid_url) and pdf.grobid_alive(ctx.http, grobid_url)
    log.info("GROBID %s", "available" if ok else "not running -> PDFs parsed with PyMuPDF")
    return ok


def reparse(ctx):
    """Re-extract every PDF-based paper with GROBID (needs a running GROBID server)."""
    if not grobid_status(ctx):
        log.error("Start GROBID first (see README), then rerun `reparse`.")
        return
    rows = ctx.state.db.execute(
        "SELECT * FROM candidates WHERE parser IN ('pymupdf','pdf_only') AND status IN ('accepted','rejected')"
    ).fetchall()
    changed = Counter()
    for row in tqdm(rows, desc="reparse", unit="paper"):
        path = ctx.work / "cache/pdf" / f"{row['paper_id']}.pdf"
        if not path.exists():
            changed["no_cached_pdf"] += 1
            continue
        status, reason, parser, via, _ = process_pdf_bytes(ctx, row, path.read_bytes(), True, row["via"])
        ctx.state.set_status(row["paper_id"], status, reason, parser, row["via"])
        changed[f"{row['status']}->{status} ({parser})"] += 1
    log.info("Reparse results: %s", dict(changed))


def _assemble(pid, venue_key, year, meta, venue, doc, parser, via):
    sections = doc.get("sections") or []
    body = "\n\n".join((f"## {s['heading']}\n\n{s['text']}" if s["heading"] else s["text"]).strip()
                       for s in sections if s["text"] or s["heading"])
    abstract = doc.get("abstract") or meta.get("abstract_epmc") or ""
    full = f"## Abstract\n\n{abstract}\n\n{body}".strip() if abstract else body
    return {
        "paper_id": pid,
        "venue": venue_key,
        "venue_name": venue["name"],
        "year": year,
        "doi": meta.get("doi"), "pmid": meta.get("pmid"), "pmcid": meta.get("pmcid"),
        "title": doc.get("title") or meta.get("title"),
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
        "sections": sections,
        "full_text": full,
        "references": doc.get("references", []),
        "n_words": len(body.split()),
    }


def fetch(ctx, target=None):
    target = int(target or ctx.cfg["target_total"])
    grobid_ok = grobid_status(ctx)
    log.info("Bright Data fallback %s", "enabled" if ctx.http.unlocker_enabled else "disabled (no env vars)")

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
                status, reason, parser, via, _ = _process(ctx, row, grobid_ok)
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
        # (if nothing progressed, the venues hit by `exhausted`/`dropped` change `level` next loop;
        #  the level arithmetic guarantees termination)
    bar.close()
    log.info("Accepted per venue: %s", dict(acc))
    log.info("Bright Data unlocker requests this run: %d", ctx.http.unlocker_calls)


# ---------------------------------------------------------------- export

META_COLS = ["paper_id", "venue", "venue_name", "year", "doi", "pmid", "pmcid", "title", "authors", "journal",
             "volume", "issue", "pages", "first_publication_date", "article_type", "subjects", "pub_types",
             "keywords", "mesh", "license", "is_open_access", "cited_by_count", "source_url", "retrieved_via",
             "parser", "retrieved_at", "n_words", "n_references", "text_path"]


def _join(items):
    return "; ".join(str(x) for x in (items or []) if x)


def _md(doc):
    head = [f"# {doc['title']}", "",
            f"*{doc['venue_name']} {doc['year']}*  ",
            f"DOI: {doc.get('doi') or '-'} | PMID: {doc.get('pmid') or '-'} | PMCID: {doc.get('pmcid') or '-'}  ",
            f"Authors: {_join(doc.get('authors'))}", "", doc["full_text"]]
    if doc.get("references"):
        head += ["", "## References", ""] + [f"{i}. {r}" for i, r in enumerate(doc["references"], 1)]
    return "\n".join(head) + "\n"


def export(ctx):
    out = ctx.out
    out.mkdir(parents=True, exist_ok=True)
    rows = ctx.state.rows("accepted")
    counts = Counter()
    parsers = Counter()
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
            parsers[doc["parser"]] += 1
    _write_provenance(ctx, rows)
    _write_card(ctx, counts, parsers)
    log.info("Exported %d papers to %s", sum(counts.values()), out.resolve())


PROV_COLS = ["paper_id", "venue", "year", "doi", "pmid", "pmcid", "title", "eligible", "prefilter_reason",
             "status", "reason", "parser", "via", "updated_at"]
AUDIT_COLS = ["paper_id", "venue", "year", "title", "doi", "text_path",
              "is_original_research (y/n)", "text_clean (y/n)", "notes"]


def _write_provenance(ctx, accepted_rows, audit_n=30):
    """Every candidate with its fate (how each paper was selected), plus a hand-audit sample."""
    pdir = ctx.out / "provenance"
    pdir.mkdir(exist_ok=True)
    with open(pdir / "candidates.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(PROV_COLS)
        for r in ctx.state.db.execute(f"SELECT {', '.join(PROV_COLS)} FROM candidates ORDER BY venue, year"):
            w.writerow(list(r))
    # stratified audit sample: round-robin over venues, seeded order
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


def _write_card(ctx, counts, parsers):
    years = sorted({y for _, y in counts})
    lines = ["# Medical informatics paper corpus", "",
             f"Built {datetime.now():%Y-%m-%d} with mi_corpus. Original research only (no reviews, "
             f"editorials, comments), {ctx.years[0]}–{ctx.years[1]}.", "",
             "Text only: figures, tables and display formulas are removed. "
             "Licenses vary per paper (see `license`); for lab research use, do not redistribute publicly.", "",
             "| venue | " + " | ".join(map(str, years)) + " | total |",
             "|---|" + "---|" * (len(years) + 1)]
    for v in ctx.venues:
        row = [counts.get((v, y), 0) for y in years]
        lines.append(f"| {v} | " + " | ".join(map(str, row)) + f" | {sum(row)} |")
    lines += ["", "Parsers: " + ", ".join(f"{k}={n}" for k, n in parsers.items()), "",
              "## Files", "- `papers.jsonl`: one JSON record per paper (metadata, abstract, sections, full_text, references)",
              "- `metadata.csv`: metadata only, one row per paper",
              "- `text/<venue>/<paper_id>.md`: readable full text",
              "- `pdf_fallback/`: PDFs only for papers whose text could not be extracted",
              "- `provenance/candidates.csv`: every paper considered, with why it was kept, excluded or failed",
              "- `provenance/audit_sample.csv`: 30 papers across venues for a hand check of the filters and text", ""]
    (ctx.out / "README.md").write_text("\n".join(lines), encoding="utf-8")


def status(ctx):
    print(f"{'venue':<10} {'year':>5} {'found':>6} {'eligible':>8} {'accepted':>8} {'rejected':>8} {'failed':>7}")
    for r in ctx.state.summary():
        print(f"{r['venue']:<10} {str(r['year']):>5} {r['found']:>6} {r['eligible'] or 0:>8} "
              f"{r['accepted'] or 0:>8} {r['rejected'] or 0:>8} {r['failed'] or 0:>7}")
    print(f"\nTotal accepted: {ctx.state.count(status='accepted')}")
    y0, y1 = ctx.years
    pre = ctx.state.db.execute(
        "SELECT venue, prefilter_reason, COUNT(*) n FROM candidates WHERE eligible=0 AND year BETWEEN ? AND ?"
        " GROUP BY venue, prefilter_reason ORDER BY venue, n DESC", (y0, y1)).fetchall()
    if pre:
        print("\nExcluded before download (metadata rules):")
        for r in pre:
            print(f"  {r['venue']:<10} {r['n']:>5}  {r['prefilter_reason']}")
    reasons = ctx.state.db.execute(
        "SELECT venue, status, reason, COUNT(*) n FROM candidates WHERE status IN ('rejected','failed')"
        " GROUP BY venue, status, reason ORDER BY n DESC LIMIT 25").fetchall()
    if reasons:
        print("\nTop rejection/failure reasons:")
        for r in reasons:
            print(f"  {r['venue']:<10} {r['status']:<8} {r['n']:>5}  {r['reason']}")
