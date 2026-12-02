"""Europe PMC: the listing source for biomedical journals and proceedings, plus a backup full-text endpoint.

Europe PMC (https://europepmc.org) indexes PubMed and PubMed Central and has a free, documented REST API.
This module uses two of its endpoints:

    /search                 list papers matching a query, 500 per page, with full ("core") metadata
    /{PMCID}/fullTextXML    the full text of an open access paper as JATS XML (used by fulltext/pmc.py)

Venue config:

    listing:
      source: europepmc
      query: 'JOURNAL:"NPJ Digit Med"'        # Europe PMC search syntax; ISSN:"2398-6352" also works

The year filter is added automatically: (query) AND (PUB_YEAR:[first TO last+1]). The extra year catches
proceedings printed the year after their conference; the rules then cut precisely by each venue's year rule.
"""

import logging

from tqdm import tqdm

from ..core.util import strip_tags
from .base import ListingSource, SearchIncomplete

log = logging.getLogger(__name__)
BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"

PAGE_SIZE = 500                  # pages of 1,000 core records can take over a minute to arrive
SEARCH_TIMEOUT = (10, 180)       # (seconds to connect, seconds to wait for one page)
MIN_COMPLETENESS = 0.97          # Europe PMC's announced hitCount runs slightly above what paging returns


def search_all(http, query, desc="search"):
    """Yield every core-format record for a query, following the cursor from page to page.

    Pagination: the first request uses cursorMark="*" ("start"); every answer carries nextCursorMark, the
    bookmark for the next page. The loop stops when no new cursor comes back.

    Raises SearchIncomplete if a page fails 3 times, or if fewer than 97% of the announced records arrived,
    so a partial result is never mistaken for the full one.
    """
    cursor = "*"
    bar = None
    got, total = 0, None
    try:
        while True:
            data = None
            for attempt in range(3):
                data = http.get_json(f"{BASE}/search", params={
                    "query": query, "format": "json", "resultType": "core",
                    "pageSize": PAGE_SIZE, "cursorMark": cursor,
                }, timeout=SEARCH_TIMEOUT)
                if data is not None:
                    break
                log.warning("Europe PMC search page failed (attempt %d/3), retrying: %s", attempt + 1, query)
            if data is None:
                raise SearchIncomplete(f"got {got} of {total} records for: {query}")
            if bar is None:
                total = int(data.get("hitCount", 0))
                bar = tqdm(total=total, desc=desc, unit="rec")
            results = (data.get("resultList") or {}).get("result", [])
            for r in results:
                bar.update(1)
                got += 1
                yield r
            nxt = data.get("nextCursorMark")
            if not results or not nxt or nxt == cursor:
                break
            cursor = nxt
    finally:
        if bar is not None:
            bar.close()
    if total and got < total:
        if got < MIN_COMPLETENESS * total:
            raise SearchIncomplete(f"got {got} of {total} records for: {query}")
        log.info("Europe PMC announced %d records, returned %d (normal small gap)", total, got)


def normalize(r):
    """Flatten one nested Europe PMC record into a META dict (core/records.py).

    The abstract is stored as 'abstract_epmc' (the mi_corpus name, kept for compatibility with existing state
    databases; core.records.meta_abstract reads either name).
    """
    ji = r.get("journalInfo") or {}
    j = ji.get("journal") or {}
    authors = []
    for a in (r.get("authorList") or {}).get("author", []):
        name = a.get("fullName") or " ".join(x for x in (a.get("firstName"), a.get("lastName")) if x)
        if name:
            authors.append(name)
    year = r.get("pubYear")
    doi = (r.get("doi") or "").strip().lower() or None
    return {
        "doi": doi,
        "pmid": r.get("pmid"),
        "pmcid": r.get("pmcid"),
        "title": strip_tags(r.get("title")),
        "authors": authors,
        "journal": j.get("title"),
        "journal_abbrev": j.get("isoabbreviation") or j.get("medlineAbbreviation"),
        "volume": ji.get("volume"),
        "issue": ji.get("issue"),
        "pages": r.get("pageInfo"),
        "pub_year": int(year) if year and str(year).isdigit() else None,
        "first_publication_date": r.get("firstPublicationDate"),
        "abstract_epmc": strip_tags(r.get("abstractText")),
        "pub_types": list((r.get("pubTypeList") or {}).get("pubType", [])),
        "keywords": list((r.get("keywordList") or {}).get("keyword", [])),
        "mesh": [m.get("descriptorName") for m in (r.get("meshHeadingList") or {}).get("meshHeading", [])
                 if m.get("descriptorName")],
        "license": r.get("license"),
        "is_open_access": r.get("isOpenAccess") == "Y",
        "in_epmc": r.get("inEPMC") == "Y",
        "cited_by_count": r.get("citedByCount"),
    }


def fulltext_xml(http, pmcid):
    """Full text of an open access paper as JATS XML bytes, or None. (Backup route; see fulltext/pmc.py.)"""
    r = http.get(f"{BASE}/{pmcid}/fullTextXML", retries=2)
    if r is None or not r.ok or b"<article" not in r.content[:5000]:
        return None
    return r.content


class EuropePMC(ListingSource):
    """Listing source backed by the Europe PMC search API."""

    name = "europepmc"

    def check_config(self, venue_key, listing):
        if not listing.get("query"):
            raise ValueError(f"venue '{venue_key}': listing.query is required for source europepmc")

    def search(self, ctx, venue_key, venue, years):
        y0, y1 = years
        query = f"({venue['listing']['query']}) AND (PUB_YEAR:[{y0} TO {y1 + 1}])"
        # Venues that share a query (MEDINFO and MIE both search one book series) reuse one download
        # within the same `enumerate` pass (the pipeline empties listing_cache at the start of each pass).
        cache = ctx.memo.setdefault("listing_cache", {}).setdefault("europepmc", {})
        if query not in cache:
            cache[query] = list(search_all(ctx.http, query, desc=f"search {venue_key}"))
        for rec in cache[query]:
            yield normalize(rec)
