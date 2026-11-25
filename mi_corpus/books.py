"""Whole-book route for MEDINFO and MIE (Studies in Health Technology and Informatics).

The publisher blocks scripted per-paper downloads, but each proceedings volume is open access and can be
downloaded as one PDF (in a browser if needed). This module:
  1. `download`: tries to fetch each configured volume PDF directly; lists the ones you must get by hand.
  2. `split`: cuts every volume PDF in books_dir into papers, using the page ranges from the metadata.

Finding a paper's pages: printed page p sits at PDF index p - 1 + offset, where offset is the front
matter length. The offset is taken as the most common value over all DOI hits in the volume (each
article's first page prints its own DOI); DOIs cited in reference lists only add scattered noise.
Every paper's first page is then verified by its DOI or title before it is cut out.
"""

import json
import logging
import re
from collections import Counter, defaultdict
from pathlib import Path

from tqdm import tqdm

from .filters import page_count

log = logging.getLogger(__name__)
DOI_RE = re.compile(r"10\.3233/\s*(SHTI\s*\d{6})", re.I)
VOLUME_URL = "https://ebooks.iospress.nl/pdf/doi/10.3233/SHTI{vol}"


def _pymupdf():
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    return pymupdf


def books_dir(ctx):
    d = Path((ctx.cfg.get("paths") or {}).get("books_dir", "./books"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def shti_venues(ctx):
    return {k: v for k, v in ctx.venues.items() if v.get("year_rule") == "volume_map"}


def _sid(doi):
    """'10.3233/shti240001' -> 'SHTI240001'."""
    return doi.split("/")[-1].upper().replace(" ", "") if doi else None


def _start_end(pages):
    m = re.match(r"^\s*(\d+)\s*[-–]\s*(\d+)\s*$", pages or "")
    if not m:
        m1 = re.match(r"^\s*(\d+)\s*$", pages or "")
        return (int(m1.group(1)), int(m1.group(1))) if m1 else (None, None)
    a = int(m.group(1))
    n = page_count(pages)
    return a, a + n - 1


def _norm(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


STOP = {"a", "an", "the", "of", "for", "and", "in", "on", "to", "with", "by", "from", "at", "as", "using",
        "based", "towards", "toward", "via", "its", "is", "are", "study", "analysis", "approach"}


def _title_on_page(title, page_text):
    words = [w for w in _norm(title).split() if w not in STOP][:6]
    if len(words) < 3:
        return False
    page = " " + _norm(page_text) + " "
    return sum(f" {w} " in page for w in words) >= max(3, len(words) - 1)


def download(ctx):
    """Try to download every configured volume PDF. Returns the list of (volume, url) still missing."""
    d = books_dir(ctx)
    missing = []
    vols = sorted({int(vol) for v in shti_venues(ctx).values() for vol in (v.get("volumes") or {})})
    for vol in tqdm(vols, desc="volumes", unit="book"):
        dest = d / f"SHTI{vol}.pdf"
        if dest.exists() and dest.stat().st_size > 100_000:
            continue
        url = VOLUME_URL.format(vol=vol)
        content, _, via = ctx.http.fetch_robust(url)
        if content and content[:5] == b"%PDF-":
            dest.write_bytes(content)
            log.info("Downloaded volume %d (%.0f MB, %s)", vol, len(content) / 1e6, via)
        else:
            missing.append((vol, url))
    if missing:
        log.warning("%d volume(s) need a manual download. Open each link in your browser, save the PDF as "
                    "SHTI<volume>.pdf into %s, then run `books` again:", len(missing), d.resolve())
        for vol, url in missing:
            log.warning("  volume %d: %s   (or https://journals.sagepub.com/doi/book/10.3233/SHTI%d)",
                        vol, url, vol)
    return missing


def _scan(pdfdoc):
    """SHTI id -> list of page indexes where it is printed."""
    hits = defaultdict(list)
    for i, page in enumerate(pdfdoc):
        for m in DOI_RE.finditer(page.get_text("text")):
            hits[m.group(1).upper().replace(" ", "")].append(i)
    return hits


def split(ctx, grobid_ok, process_pdf_bytes):
    """Cut every volume in books_dir into papers and process the eligible, not yet accepted ones."""
    pymupdf = _pymupdf()
    venues = list(shti_venues(ctx))
    if not venues:
        return {}
    marks = ",".join("?" * len(venues))
    all_rows = ctx.state.db.execute(
        f"SELECT * FROM candidates WHERE venue IN ({marks}) AND doi IS NOT NULL", venues).fetchall()
    known = {_sid(r["doi"]): r for r in all_rows}
    todo = {s: r for s, r in known.items() if r["eligible"] and r["status"] != "accepted"}
    results = Counter()
    pdfs = sorted(books_dir(ctx).glob("*.pdf"))
    if not pdfs:
        log.warning("No volume PDFs in %s. Run `books --download` first.", books_dir(ctx).resolve())
        return results

    for path in pdfs:
        try:
            book = pymupdf.open(path)
        except Exception as e:
            log.error("Cannot open %s: %s", path.name, e)
            continue
        hits = _scan(book)
        offsets = Counter()
        for sid, idxs in hits.items():
            row = known.get(sid)
            if row is None:
                continue
            a, _ = _start_end(json.loads(row["meta_json"]).get("pages"))
            if a is None:
                continue
            for i in idxs:
                offsets[i - (a - 1)] += 1
        if not offsets:
            log.warning("%s: no known MEDINFO/MIE paper found in it (wrong file or volume not configured)", path.name)
            continue
        offset, support = offsets.most_common(1)[0]
        # the book's own volume: the volume of the papers whose DOI sits exactly where the offset predicts
        vols = Counter()
        for sid, idxs in hits.items():
            row = known.get(sid)
            if row is None:
                continue
            m = json.loads(row["meta_json"])
            a, _ = _start_end(m.get("pages"))
            if a is not None and (a - 1 + offset) in idxs:
                vols[str(m.get("volume"))] += 1
        book_vol = vols.most_common(1)[0][0] if vols else None
        log.info("%s: %d pages, volume %s, page offset %d (supported by %d DOI matches)",
                 path.name, len(book), book_vol, offset, support)

        # undo earlier matches from this file that belong to another volume (fixed in v0.5.3)
        reset = 0
        for r in ctx.state.db.execute("SELECT * FROM candidates WHERE via=?", (f"book:{path.name}",)).fetchall():
            if str(json.loads(r["meta_json"]).get("volume")) != book_vol:
                ctx.state.set_status(r["paper_id"], "failed", "book_mismatch_reset", None, None)
                (ctx.work / "parsed" / f"{r['paper_id']}.json").unlink(missing_ok=True)
                todo[_sid(r["doi"])] = ctx.state.db.execute(
                    "SELECT * FROM candidates WHERE paper_id=?", (r["paper_id"],)).fetchone()
                reset += 1
        if reset:
            log.warning("%s: undid %d earlier matches that belong to other volumes", path.name, reset)

        in_book = []
        for sid, row in todo.items():
            meta = json.loads(row["meta_json"])
            if str(meta.get("volume")) != book_vol:
                continue
            a, b = _start_end(meta.get("pages"))
            if a is None:
                continue
            s, e = a - 1 + offset, b - 1 + offset
            if s < 0 or e >= len(book):
                continue
            first = book[s].get_text("text")
            norm_first = re.sub(r"\s+", "", first).upper()
            if sid not in norm_first and not _title_on_page(row["title"] or "", first):
                continue
            in_book.append((sid, row, s, e))

        for sid, row, s, e in tqdm(in_book, desc=f"split {path.stem}", unit="paper"):
            sub = pymupdf.open()
            sub.insert_pdf(book, from_page=s, to_page=e)
            try:
                status, reason, parser, via, _ = process_pdf_bytes(ctx, row, sub.tobytes(), grobid_ok,
                                                                   f"book:{path.name}")
            except Exception as ex:
                log.exception("Error processing %s from %s", row["paper_id"], path.name)
                status, reason, parser, via = "failed", f"exception:{type(ex).__name__}", None, None
            ctx.state.set_status(row["paper_id"], status, reason, parser, via)
            results[status] += 1
            todo.pop(sid, None)
    log.info("Book split results: %s", dict(results))
    return results
