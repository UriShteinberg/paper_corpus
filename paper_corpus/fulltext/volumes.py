"""Whole-volume route: cut proceedings published as one big PDF per volume into individual papers.

Why it exists: some publishers block scripted per-paper downloads, but release each proceedings volume as one
open access PDF (in November 2026: IOS Press, for MEDINFO and MIE in Studies in Health Technology and
Informatics). This module is used by the `books` command, not by `fetch`.

  `books --download`  tries to download every configured volume; lists any you must download in a browser.
  `books`             cuts every volume PDF found in books_dir into papers and processes them.

How a paper is located inside a volume:
  * Every paper's first page prints its own DOI (e.g. "doi:10.3233/SHTI240826"); `doi_pattern` finds them.
  * The metadata gives each paper's printed pages (e.g. 1234-1238). Printed page p sits at PDF page
    p - 1 + offset, where offset is the length of the front matter (title pages, preface, table of contents).
  * The offset is the most common value of (pdf_page - (printed_first_page - 1)) over all DOI hits. DOIs cited
    in reference lists only add scattered noise, so the most common value is the real one.
  * The book's own volume is the volume of the papers whose DOI sits exactly where the offset predicts. Only
    papers of that volume are cut from it. Earlier matches from the same file that belong to another volume are
    undone (status failed, reason book_mismatch_reset) so the right book can supply them.
  * Before cutting, each paper's first page must show its DOI or most of its title words.

Venue config (YAML anchors let MEDINFO and MIE share it):

    volume_files:
      doi_pattern: '10\\.3233/\\s*(SHTI\\s*\\d{6})'          # one group: the ID printed on the page
      download_url: 'https://ebooks.iospress.nl/pdf/doi/10.3233/SHTI{volume}'
      manual_url: 'https://journals.sagepub.com/doi/book/10.3233/SHTI{volume}'   # shown if download fails
      file_name: 'SHTI{volume}.pdf'

The paper's ID for matching is the last part of its DOI, upper-cased: 10.3233/shti240826 -> SHTI240826.
`books` is not limited by target_total: it processes every eligible paper in every volume it opens.
"""

import json
import logging
import re
from collections import Counter, defaultdict
from pathlib import Path

from tqdm import tqdm

from ..core.rules import page_count

log = logging.getLogger(__name__)

STOP = {"a", "an", "the", "of", "for", "and", "in", "on", "to", "with", "by", "from", "at", "as", "using",
        "based", "towards", "toward", "via", "its", "is", "are", "study", "analysis", "approach"}


def _pymupdf():
    try:
        import pymupdf
    except ImportError:  # older installs
        import fitz as pymupdf
    return pymupdf


def books_dir(ctx):
    """The folder holding volume PDFs (paths.books_dir), created if missing."""
    d = Path((ctx.cfg.get("paths") or {}).get("books_dir", "./books"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def volume_venues(ctx):
    """Enabled venues that have a `volume_files:` block."""
    return {k: v for k, v in ctx.venues.items() if v.get("volume_files")}


def _sid(doi):
    """'10.3233/shti240001' -> 'SHTI240001' (the ID printed on the paper's first page)."""
    return doi.split("/")[-1].upper().replace(" ", "") if doi else None


def _start_end(pages):
    """Printed (first, last) page from '1234-1238' or '1234-8'; (None, None) if unreadable."""
    m = re.match(r"^\s*(\d+)\s*[-–]\s*(\d+)\s*$", pages or "")
    if not m:
        m1 = re.match(r"^\s*(\d+)\s*$", pages or "")
        return (int(m1.group(1)), int(m1.group(1))) if m1 else (None, None)
    a = int(m.group(1))
    return a, a + page_count(pages) - 1


def _norm(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _title_on_page(title, page_text):
    """True if most of the title's first 6 meaningful words appear on the page (common words ignored)."""
    words = [w for w in _norm(title).split() if w not in STOP][:6]
    if len(words) < 3:
        return False
    page = " " + _norm(page_text) + " "
    return sum(f" {w} " in page for w in words) >= max(3, len(words) - 1)


def download(ctx):
    """Try to download every configured volume PDF. Returns [(volume, url)] still missing."""
    d = books_dir(ctx)
    missing = []
    seen = set()
    for key, v in volume_venues(ctx).items():
        vf = v["volume_files"]
        for vol in sorted(int(x) for x in (v.get("volumes") or {})):
            if vol in seen:
                continue
            seen.add(vol)
            dest = d / vf.get("file_name", "volume_{volume}.pdf").format(volume=vol)
            if dest.exists() and dest.stat().st_size > 100_000:
                continue
            url = vf["download_url"].format(volume=vol) if vf.get("download_url") else None
            content = None
            if url:
                content, _, via = ctx.http.fetch_robust(url)
            if content and content[:5] == b"%PDF-":
                dest.write_bytes(content)
                log.info("Downloaded volume %d (%.0f MB, %s)", vol, len(content) / 1e6, via)
            else:
                missing.append((vol, url))
                manual = vf.get("manual_url", "").format(volume=vol)
                log.warning("  volume %d: download it in your browser and save it as %s   %s %s",
                            vol, dest.name, url or "", f"(or {manual})" if manual else "")
    if missing:
        log.warning("%d volume(s) need a manual download into %s; then run `books` again.",
                    len(missing), d.resolve())
    return missing


def _scan(pdfdoc, patterns):
    """{printed paper ID: [PDF page indexes where it appears]} for every DOI pattern match in the book."""
    hits = defaultdict(list)
    for i, page in enumerate(pdfdoc):
        text = page.get_text("text")
        for rx in patterns:
            for m in rx.finditer(text):
                hits[m.group(1).upper().replace(" ", "")].append(i)
    return hits


def split(ctx, grobid_ok, process_pdf_bytes, replace_direct=False):
    """Cut every volume PDF in books_dir into papers and process the eligible, not-yet-accepted ones.

    `process_pdf_bytes` is pipeline.process_pdf_bytes (passed in to avoid a circular import). It parses the
    PDF piece, applies postfilter and returns (status, reason, parser, via, doc). Returns a Counter of statuses.

    replace_direct=True also re-cuts papers already accepted from another source (e.g. a repository copy found
    through Unpaywall): the published volume is the authoritative version, and repository copies can be an
    author's draft or, occasionally, the wrong file.
    """
    pymupdf = _pymupdf()
    venues = volume_venues(ctx)
    if not venues:
        return {}
    patterns = [re.compile(p, re.I) for p in {v["volume_files"]["doi_pattern"] for v in venues.values()}]
    marks = ",".join("?" * len(venues))
    all_rows = ctx.state.db.execute(
        f"SELECT * FROM candidates WHERE venue IN ({marks}) AND doi IS NOT NULL", list(venues)).fetchall()
    known = {_sid(r["doi"]): r for r in all_rows}
    todo = {s: r for s, r in known.items() if r["eligible"] and (
        r["status"] != "accepted" or (replace_direct and not (r["via"] or "").startswith("book:")))}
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
        hits = _scan(book, patterns)

        # 1. page offset: the most common (pdf_index - (printed_first_page - 1)) over all DOI hits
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
            log.warning("%s: no known paper found in it (wrong file, or volume not configured)", path.name)
            continue
        offset, support = offsets.most_common(1)[0]

        # 2. the book's own volume: papers whose DOI sits exactly where the offset predicts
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

        # 3. undo earlier matches from this file that belong to another volume
        reset = 0
        for r in ctx.state.db.execute("SELECT * FROM candidates WHERE via=?", (f"book:{path.name}",)).fetchall():
            if str(json.loads(r["meta_json"]).get("volume")) != book_vol:
                ctx.state.set_status(r["paper_id"], "failed", "book_mismatch_reset", None, None)
                (ctx.work / "parsed" / f"{r['paper_id']}.json").unlink(missing_ok=True)
                todo[_sid(r["doi"])] = ctx.state.get(r["paper_id"])
                reset += 1
        if reset:
            log.warning("%s: undid %d earlier matches that belong to other volumes", path.name, reset)

        # 4. locate and verify each paper of this volume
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
            if sid not in re.sub(r"\s+", "", first).upper() and not _title_on_page(row["title"] or "", first):
                continue
            in_book.append((sid, row, s, e))

        # 5. cut each paper out as its own small PDF and process it like any downloaded PDF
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
