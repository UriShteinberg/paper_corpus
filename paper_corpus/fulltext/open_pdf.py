"""Find a legal free PDF of a paper and download it.

Candidate URLs are tried cheapest first:
  1. Unpaywall (https://unpaywall.org): give it a DOI, it lists free copies, often in university repositories.
  2. The venue's `pdf_url_patterns` from config.yaml, e.g. "https://ebooks.iospress.nl/pdf/doi/{doi}".
     Placeholders: {doi}, {source_id}.
  3. The publisher's landing page (https://doi.org/<DOI>) and its <meta name="citation_pdf_url"> tag.

Two safety valves keep a run fast and polite:
  * Hosts in `pdf.blocked_hosts` (config.yaml) are never used. PMC and Europe PMC forbid automated PDF
    downloads from their websites.
  * A source that answers MISS_LIMIT times in a row without a PDF is skipped for the rest of the run, so papers
    with no free copy fail in about a second instead of tens of seconds.

A download only counts if the bytes really are a PDF (they start with "%PDF-").
"""

import logging
import re
from urllib.parse import urljoin, urlparse

from .base import Fetcher, Got, Miss

log = logging.getLogger(__name__)

MISS_LIMIT = 5
DEFAULT_BLOCKED_HOSTS = ["pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov",
                         "europepmc.org", "www.europepmc.org"]
_META_PDF = [
    re.compile(rb'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']', re.I),
    re.compile(rb'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']', re.I),
]


def _source(url):
    """Which 'source' a URL belongs to, for the miss counter: 'landing' or the host name."""
    return "landing" if url.startswith("https://doi.org/") else urlparse(url).netloc


def _landing_pdf_urls(http, doi, misses):
    """PDF links announced on the publisher's landing page."""
    if misses.get("landing", 0) >= MISS_LIMIT:
        return
    landing, final_url, _ = http.fetch_robust(f"https://doi.org/{doi}")
    if not landing or b"citation_pdf_url" not in landing:
        misses["landing"] = misses.get("landing", 0) + 1
        if misses["landing"] == MISS_LIMIT:
            log.info("publisher landing pages gave no PDF link %d times in a row; skipping them", MISS_LIMIT)
        return
    for pat in _META_PDF:
        m = pat.search(landing)
        if m:
            u = m.group(1).decode("utf-8", "ignore").replace("&amp;", "&")
            yield urljoin(final_url, u) if u.startswith("/") else u


def candidate_pdf_urls(http, meta, email, settings, misses):
    """Lazily yield candidate PDF URLs for one paper, cheapest first, skipping blocked hosts and repeats.

    settings: {"patterns": [...], "blocked_hosts": [...], "use_unpaywall": bool, "use_landing_page": bool}
    """
    seen = set()
    blocked = {h.lower() for h in settings.get("blocked_hosts", DEFAULT_BLOCKED_HOSTS)}
    doi = meta.get("doi")

    def fresh(urls):
        for u in urls:
            if urlparse(u).netloc.lower() in blocked:
                continue
            if u not in seen:
                seen.add(u)
                yield u

    if doi and settings.get("use_unpaywall", True):
        data = http.get_json(f"https://api.unpaywall.org/v2/{doi}", params={"email": email})
        if data:
            locs = [data.get("best_oa_location")] + list(data.get("oa_locations") or [])
            yield from fresh(loc["url_for_pdf"] for loc in locs if loc and loc.get("url_for_pdf"))
    filled = []
    for p in settings.get("patterns", []):
        try:
            filled.append(p.format(doi=doi or "", source_id=meta.get("source_id") or ""))
        except (KeyError, IndexError):
            log.warning("bad pdf_url_patterns entry: %s", p)
    yield from fresh(filled)
    if doi and settings.get("use_landing_page", True):
        yield from fresh(_landing_pdf_urls(http, doi, misses))


def get_pdf(http, meta, email, settings, misses):
    """Return (pdf_bytes, url, via) or (None, None, reason). `misses` is the run's per-source miss counter."""
    last = "no_candidates"
    for url in candidate_pdf_urls(http, meta, email, settings, misses):
        src = _source(url)
        if misses.get(src, 0) >= MISS_LIMIT:
            last = "source_skipped"
            continue
        content, final, via = http.fetch_robust(url)
        if content and content[:5] == b"%PDF-":
            misses[src] = 0
            return content, final, via
        misses[src] = misses.get(src, 0) + 1
        if misses[src] == MISS_LIMIT:
            log.info("%s returned no PDF %d times in a row; skipping it from now on", src, MISS_LIMIT)
        last = via if not content else "not_a_pdf"
        log.debug("PDF candidate failed %s: %s", url, last)
    return None, None, last


def settings_for(ctx, venue):
    """Merge the global `pdf:` settings with the venue's `pdf_url_patterns`."""
    g = ctx.cfg.get("pdf") or {}
    return {"patterns": list(venue.get("pdf_url_patterns") or []),
            "blocked_hosts": g.get("blocked_hosts", DEFAULT_BLOCKED_HOSTS),
            "use_unpaywall": g.get("use_unpaywall", True),
            "use_landing_page": g.get("use_landing_page", True)}


class OpenPDF(Fetcher):
    """A free PDF via Unpaywall, URL patterns or the publisher's landing page."""

    name = "open_pdf"

    def can_try(self, meta, venue):
        if meta.get("doi"):
            return True, ""
        if meta.get("source_id") and any("{source_id}" in p for p in venue.get("pdf_url_patterns") or []):
            return True, ""
        return False, "no_doi"

    def fetch(self, ctx, meta, venue):
        misses = ctx.memo.setdefault("pdf_misses", {})
        content, url, via = get_pdf(ctx.http, meta, ctx.cfg["contact_email"], settings_for(ctx, venue), misses)
        if content is None:
            return Miss(f"no_pdf:{via}")
        return Got("pdf", content, via, url)
