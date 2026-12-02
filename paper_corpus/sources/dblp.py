"""DBLP: the listing source for computer science conferences (NeurIPS, ICML, ICLR, AAAI, KDD, ...).

TWO WAYS TO READ DBLP
  1. The dblp XML dump (recommended, and needed since dblp.org put its pages and API behind a browser check in
     late 2026). dblp publishes all its data as one file, a monthly snapshot with a DOI, meant for bulk use:
     https://doi.org/10.4230/dblp.xml . Download the newest dblp-YYYY-MM-DD.xml.gz once (about 1 GB) and set
         dblp_dump: ./dblp/dblp-2026-12-01.xml.gz
     in the config. `enumerate` reads it once (a few minutes), keeps only the venues in the config, and caches
     the result in work/cache/dblp_dump_index.json, so later runs take seconds. No DTD file is needed. The
     snapshot also makes the corpus reproducible: cite it in the paper.
  2. The live search API (used when dblp_dump is not set), described below.

dblp (https://dblp.org) indexes the tables of contents of nearly every computer science venue. Its metadata is
released under CC0 and its search API is free. For each paper it gives the title, authors, year, pages, DOI
(when there is one) and the link to the paper's official page ("ee"), which the `open_pdf` fetcher follows to
the PDF. It has no abstracts: GROBID reads the abstract from the PDF.

Each proceedings volume is a "table of contents" with a key such as db/conf/icml/icml2024.bht. The source asks
the search API for every paper in it:

    https://dblp.org/search/publ/api?q=toc:db/conf/icml/icml2024.bht:&format=json&h=1000&f=0

Venue config:

    listing:
      source: dblp
      toc: ["db/conf/icml/icml{year}.bht"]        # one or more keys; {year} is filled in for every year
      # some venues split a year into volumes, e.g. KDD 2025:
      # toc: ["db/conf/kdd/kdd{year}.bht", "db/conf/kdd/kdd{year}-1.bht", "db/conf/kdd/kdd{year}-2.bht"]

A key that does not exist simply returns no papers, so listing a few likely names per venue is safe. If a
venue/year shows 0 papers after `enumerate`, open the venue's page on dblp.org, click the year's "[contents]"
link and copy the key from the address (db/conf/<venue>/<name>.bht).
"""

import gzip
import html.entities
import json
import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from tqdm import tqdm

from ..core.records import empty_meta
from .base import ListingSource, SearchIncomplete

log = logging.getLogger(__name__)
API = "https://dblp.org/search/publ/api"
PAGE = 1000                                   # dblp's maximum page size
NOT_PAPERS = re.compile(r"^(front matter|preface|foreword|proceedings of|table of contents|author index|"
                        r"organi[sz]ing committee|program committee|keynote)", re.I)


def _as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def normalize(info, venue_name):
    """One dblp hit's 'info' dict -> META (core/records.py)."""
    authors = [a.get("text") if isinstance(a, dict) else str(a)
               for a in _as_list((info.get("authors") or {}).get("author"))]
    authors = [re.sub(r"\s\d{4}$", "", a) for a in authors if a]          # dblp disambiguators: "Wei Wang 0001"
    ee = [e for e in _as_list(info.get("ee")) if isinstance(e, str)]
    landing = next((e for e in ee if "doi.org" not in e), None) or (ee[0] if ee else None)
    year = str(info.get("year") or "")
    doi = (info.get("doi") or "").strip().lower() or None
    return empty_meta(
        doi=doi,
        source_id=info.get("key"),
        title=re.sub(r"\.$", "", (info.get("title") or "").strip()),
        authors=authors,
        journal=venue_name,
        volume=info.get("volume"),
        pages=info.get("pages"),
        pub_year=int(year) if year.isdigit() else None,
        is_open_access=(info.get("access") == "open") or None,
        landing_url=landing,
        dblp_type=info.get("type"),
    )


BOT_CHECK = (b"anubis", b"not a bot")


def _api_page(http, toc, first):
    """One page of the dblp search API as JSON. Raises SearchIncomplete with the reason on failure."""
    r = http.get(API, params={"q": f"toc:{toc}:", "format": "json", "h": PAGE, "f": first}, timeout=(10, 120))
    if r is None:
        raise SearchIncomplete(f"dblp did not answer (offset {first}, {toc})")
    if any(m in r.content[:5000].lower() for m in BOT_CHECK):
        raise SearchIncomplete("dblp.org answered with a browser check (bot protection), not data. Use the dblp "
                               "XML dump instead: set dblp_dump in the config (docs/ml_venues.md)")
    try:
        return r.json()
    except ValueError:
        raise SearchIncomplete(f"dblp answered HTTP {r.status_code} without JSON (offset {first}, {toc})") from None


# ------------------------------------------------------------------------------------- the XML dump

SCANNER_VERSION = 2          # bump when scan_dump changes, so old cached indexes are rebuilt
_RECORD_START = re.compile(rb'<(inproceedings|proceedings|article|incollection)\s[^>]*key="([^"]+)"')
_ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]*);")
_KEEP_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}


def _unescape_named(text):
    """dblp.xml uses HTML entity names (&uuml;) defined in its DTD; replace them so no DTD is needed."""
    def sub(m):
        name = m.group(1)
        if name in _KEEP_ENTITIES:
            return m.group(0)
        cp = html.entities.name2codepoint.get(name)
        return chr(cp) if cp else m.group(0)
    return _ENTITY.sub(sub, text)


def record_to_info(xml_text):
    """One dump record (XML text) -> the same 'info' dict the search API gives, so normalize() serves both."""
    el = ET.fromstring(_unescape_named(xml_text))
    ee = [e.text.strip() for e in el.findall("ee") if e.text]
    doi = next((re.sub(r"^https?://(dx\.)?doi\.org/", "", e) for e in ee if "doi.org/10." in e), None)
    return {
        "key": el.get("key"),
        "title": " ".join("".join(el.find("title").itertext()).split()) if el.find("title") is not None else "",
        "year": (el.findtext("year") or "").strip(),
        "authors": {"author": [{"text": " ".join("".join(a.itertext()).split())} for a in el.findall("author")]},
        "ee": ee,
        "doi": doi,
        "pages": el.findtext("pages"),
        "volume": el.findtext("volume"),
        "access": "open" if any("oa" in (e.get("type") or "") for e in el.findall("ee")) else None,
        "type": "Editorship" if el.tag == "proceedings" else "Conference and Workshop Papers",
        "url": el.findtext("url") or "",
    }


def toc_page(toc):
    """'db/conf/icml/icml{year}.bht' (filled) -> 'db/conf/icml/icml2024.html', the value of a record's <url>."""
    return re.sub(r"\.bht$", ".html", toc)


def key_prefix(toc):
    """'db/conf/icml/icml2024.bht' -> 'conf/icml/' (every record of that venue has a key starting so)."""
    parts = toc.split("/")
    return "/".join(parts[1:3]) + "/"


def scan_dump(path, prefixes, years, desc="dblp dump"):
    """Read the dump once; return {toc page: [info, ...]} for records whose key starts with one of `prefixes`.

    Works line by line on the compressed file (dblp.xml has one element per line), so memory stays small.
    Records of other venues are skipped without being parsed.
    """
    pref = tuple(p.encode() for p in prefixes)
    lo, hi = years[0] - 1, years[1] + 1
    out, buf, end_tag, n = {}, None, None, 0

    def keep(text):
        nonlocal n
        try:
            info = record_to_info(text.decode("utf-8", "replace"))
        except ET.ParseError as e:
            log.debug("unreadable dblp record skipped (%s): %s", e, text[:200])
            return
        y = info["year"]
        if y.isdigit() and not lo <= int(y) <= hi:
            return
        out.setdefault(info["url"].split("#")[0], []).append(info)
        n += 1

    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rb") as f, tqdm(desc=desc, unit=" lines", unit_scale=True, miniters=10 ** 6) as bar:
        for i, line in enumerate(f):
            if i % 1_000_000 == 0:
                bar.update(1_000_000 if i else 0)
            # A line can end one record and start the next ("</article><inproceedings key=...>"), so keep
            # working on the rest of the line until nothing is left.
            while line:
                if buf is None:
                    m = _RECORD_START.search(line)
                    if not m:
                        break
                    if not m.group(2).startswith(pref):
                        line = line[m.end():]          # another venue's record: skip its start tag only
                        continue
                    buf, end_tag, line = [line[m.start():]], b"</" + m.group(1) + b">", b""
                else:
                    buf.append(line)
                    line = b""
                if end_tag in buf[-1]:
                    text = b"".join(buf)
                    cut = text.index(end_tag) + len(end_tag)
                    buf, line = None, text[cut:]
                    keep(text[:cut])
    log.info("dblp dump: %d records kept for %s", n, ", ".join(prefixes))
    return out


def dump_index(ctx):
    """The dump's records for every dblp venue in the config, from the cache file or one scan of the dump."""
    memo = ctx.memo.setdefault("listing_cache", {})
    if "dblp_dump" in memo:
        return memo["dblp_dump"]
    path = Path(ctx.cfg["dblp_dump"]).expanduser()
    if not path.exists():
        raise SearchIncomplete(f"dblp_dump file not found: {path} (download it first, docs/ml_venues.md)")
    prefixes = sorted({key_prefix(t) for v in ctx.venues.values() if (v.get("listing") or {}).get("source") == "dblp"
                       for t in _as_list(v["listing"]["toc"])})
    years = list(ctx.years)
    stamp = {"file": path.name, "size": path.stat().st_size, "prefixes": prefixes, "years": years,
             "scanner": SCANNER_VERSION}
    cache = ctx.work / "cache" / "dblp_dump_index.json"
    index = None
    if cache.exists():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("stamp") == stamp:
                index = data["index"]
                log.info("dblp dump: using cached index %s", cache)
        except (ValueError, KeyError):
            index = None
    if index is None:
        log.info("dblp dump: reading %s once (a few minutes); the result is cached", path)
        index = scan_dump(path, prefixes, years)
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps({"stamp": stamp, "index": index}), encoding="utf-8")
        tmp.replace(cache)
    memo["dblp_dump"] = index
    return index


def search_toc(http, toc, desc="dblp"):
    """Every hit of one dblp table of contents, following f= offsets. Raises SearchIncomplete on failure."""
    got, total, first = [], None, 0
    bar = None
    try:
        while True:
            data = _api_page(http, toc, first)
            hits = (data.get("result") or {}).get("hits") or {}
            if total is None:
                total = int(hits.get("@total", 0) or 0)
                if total == 0:
                    return []
                bar = tqdm(total=total, desc=desc, unit="rec")
            batch = _as_list(hits.get("hit"))
            got.extend(h.get("info") or {} for h in batch)
            bar.update(len(batch))
            first += PAGE
            if not batch or first >= total:
                break
    finally:
        if bar is not None:
            bar.close()
    if len(got) < total:
        raise SearchIncomplete(f"got {len(got)} of {total} dblp records for {toc}")
    return got


class DBLP(ListingSource):
    """Listing source backed by the dblp search API (tables of contents)."""

    name = "dblp"

    def check_config(self, venue_key, listing):
        toc = listing.get("toc")
        if not toc or not all(isinstance(t, str) and "{year}" in t for t in _as_list(toc)):
            raise ValueError(f"venue '{venue_key}': listing.toc needs one or more keys containing {{year}}, "
                             f"e.g. ['db/conf/icml/icml{{year}}.bht']")

    def search(self, ctx, venue_key, venue, years):
        seen = set()
        index = dump_index(ctx) if ctx.cfg.get("dblp_dump") else None
        for year in range(years[0], years[1] + 1):
            for tmpl in _as_list(venue["listing"]["toc"]):
                toc = tmpl.format(year=year)
                hits = index.get(toc_page(toc), []) if index is not None else \
                    search_toc(ctx.http, toc, desc=f"dblp {venue_key} {year}")
                for info in hits:
                    key = info.get("key")
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    if info.get("type") == "Editorship" or NOT_PAPERS.match(info.get("title") or ""):
                        continue
                    meta = normalize(info, venue.get("name"))
                    if meta["pub_year"] is None:
                        meta["pub_year"] = year
                    yield meta
