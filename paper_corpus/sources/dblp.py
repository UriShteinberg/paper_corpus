"""DBLP: the listing source for computer science conferences (NeurIPS, ICML, ICLR, AAAI, KDD, ...).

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

import logging
import re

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


def search_toc(http, toc, desc="dblp"):
    """Every hit of one dblp table of contents, following f= offsets. Raises SearchIncomplete on failure."""
    got, total, first = [], None, 0
    bar = None
    try:
        while True:
            data = http.get_json(API, params={"q": f"toc:{toc}:", "format": "json", "h": PAGE, "f": first},
                                 timeout=(10, 120))
            if data is None:
                raise SearchIncomplete(f"dblp page at offset {first} failed for {toc}")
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
        for year in range(years[0], years[1] + 1):
            for tmpl in _as_list(venue["listing"]["toc"]):
                toc = tmpl.format(year=year)
                for info in search_toc(ctx.http, toc, desc=f"dblp {venue_key} {year}"):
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
