"""Europe PMC REST API: search with cursor paging, and full-text JATS XML by PMCID."""

import logging

from tqdm import tqdm

from .util import strip_tags

log = logging.getLogger(__name__)
BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"


class SearchIncomplete(RuntimeError):
    pass


PAGE_SIZE = 500          # core-format pages of 1,000 records can take longer than a minute to arrive
SEARCH_TIMEOUT = (10, 180)


def search_all(http, query, desc="search"):
    """Yield every core-format result for a query. Raises SearchIncomplete if a page cannot be
    retrieved, so a partial result is never mistaken for the full one."""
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
    # Europe PMC's hitCount often runs a little above what cursor paging returns; every page arrived,
    # so a gap under 3% is normal. A larger gap means records really went missing.
    if total and got < total:
        if got < 0.97 * total:
            raise SearchIncomplete(f"got {got} of {total} records for: {query}")
        log.info("Europe PMC announced %d records, returned %d (normal small gap)", total, got)


def normalize(r):
    """Flatten a Europe PMC core record into our metadata fields."""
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
    r = http.get(f"{BASE}/{pmcid}/fullTextXML", retries=2)
    if r is None or not r.ok or b"<article" not in r.content[:5000]:
        return None
    return r.content
