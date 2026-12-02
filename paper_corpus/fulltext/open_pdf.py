"""Find a legal free PDF of a paper and download it.

Candidate URLs are tried cheapest first:
  0. The paper's official page (`landing_url`, e.g. from DBLP) rewritten into its PDF address with the venue's
     `pdf_url_rewrites`, e.g. OpenReview  forum?id=X  ->  pdf?id=X  (no extra request needed).
  1. Unpaywall (https://unpaywall.org): give it a DOI, it lists free copies, often in university repositories
     or arXiv.
  2. The venue's `pdf_url_patterns` from config.yaml, e.g. "https://ebooks.iospress.nl/pdf/doi/{doi}".
     Placeholders: {doi}, {source_id}.
  3. The paper's official page (landing_url, else https://doi.org/<DOI>) and its
     <meta name="citation_pdf_url"> tag, which most publishers and proceedings sites provide.

arXiv links are fetched from export.arxiv.org, the address arXiv asks scripts to use (set a 3-second rate
limit for it in config). Hosts in `pdf.blocked_hosts` and the venue's `pdf_blocked_hosts` are never used.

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
    """Which 'source' a URL belongs to, for the miss counter: the host name."""
    return urlparse(url).netloc


def _arxiv_export(u):
    """arxiv.org/pdf/... -> export.arxiv.org/pdf/... (arXiv's address for programmatic access)."""
    return re.sub(r"^https?://(www\.)?arxiv\.org/", "https://export.arxiv.org/", u)


def rewrite(url, rules):
    """Apply [from, to] replacements in order; returns None if nothing changed.

    A rule whose `from` starts with "re:" is a regular expression (Python re.sub syntax, \\1 for groups),
    e.g. PMLR:  ["re:^(https://proceedings.mlr.press/v\\d+/)([^/]+)\\.html$", "\\1\\2/\\2.pdf"]
    """
    out = url
    for a, b in rules or []:
        out = re.sub(a[3:], b, out) if a.startswith("re:") else out.replace(a, b)
    return out if out != url else None


def alternatives(url, rules):
    """Each [regex, template] rule that matches `url` gives one more candidate address, in order.

    The template is the WHOLE new address, with \\1, \\2 for the regex groups. Unlike pdf_url_rewrites
    (applied one after another to make ONE address), these are separate tries, e.g. OpenReview's API servers:
        ['openreview\\.net/forum\\?id=(.+)$', 'https://api2.openreview.net/pdf?id=\\1']
    """
    out = []
    for a, b in rules or []:
        m = re.search(a[3:] if a.startswith("re:") else a, url)
        if m:
            out.append(m.expand(b))
    return out


def _counts_as_miss(via):
    """A 'not found' answer (404/410) means this paper is not at that address, not that the site refuses us,
    so it must not count towards skipping the whole site (that skipped every older PMLR volume once)."""
    return not any(f"status={c}" in (via or "") for c in (404, 410))


def _landing_key(page_url):
    """Miss-counter key per site: 'landing:<host>', or 'landing:doi/<prefix>' for doi.org links (one publisher)."""
    m = re.match(r"https?://(dx\.)?doi\.org/(10\.\d+)/", page_url)
    return f"landing:doi/{m.group(2)}" if m else f"landing:{urlparse(page_url).netloc}"


def _landing_pdf_urls(http, page_url, misses, blocked=()):
    """PDF links announced on a paper's official page (citation_pdf_url meta tag).

    Pages of one site (or one DOI prefix) that give no PDF link MISS_LIMIT times in a row are skipped for the rest
    of the run; other sites are not affected.
    """
    key = _landing_key(page_url)
    if misses.get(key, 0) >= MISS_LIMIT:
        return
    landing, final_url, _ = http.fetch_robust(page_url)
    if final_url and urlparse(final_url).netloc.lower() in blocked:
        log.debug("%s redirected to blocked %s; not using it", page_url, final_url)
        return
    if not landing or b"citation_pdf_url" not in landing:
        misses[key] = misses.get(key, 0) + 1
        if misses[key] == MISS_LIMIT:
            log.info("%s gave no PDF link %d times in a row; skipping those pages", key, MISS_LIMIT)
        return
    misses[key] = 0
    for pat in _META_PDF:
        m = pat.search(landing)
        if m:
            u = m.group(1).decode("utf-8", "ignore").replace("&amp;", "&")
            yield urljoin(final_url, u) if u.startswith("/") else u


def candidate_pdf_urls(http, meta, email, settings, misses):
    """Lazily yield candidate PDF URLs for one paper, cheapest first, skipping blocked hosts and repeats.

    settings: {"patterns": [...], "rewrites": [[from, to], ...], "blocked_hosts": [...],
               "use_unpaywall": bool, "use_landing_page": bool}
    """
    seen = set()
    blocked = {h.lower() for h in settings.get("blocked_hosts", DEFAULT_BLOCKED_HOSTS)}
    doi = meta.get("doi")
    landing = meta.get("landing_url")

    def fresh(urls):
        for u in urls:
            if not u:
                continue
            u = _arxiv_export(u)
            if urlparse(u).netloc.lower() in blocked:
                continue
            if u not in seen:
                seen.add(u)
                yield u

    if landing and settings.get("rewrites"):
        yield from fresh([rewrite(landing, settings["rewrites"])])
    if landing and settings.get("alternatives"):
        yield from fresh(alternatives(landing, settings["alternatives"]))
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
    if settings.get("use_landing_page", True) and (landing or doi):
        # A blocked official page is NOT replaced by its doi.org link: that link leads to the same publisher.
        page = landing or f"https://doi.org/{doi}"
        if urlparse(page).netloc.lower() not in blocked:
            yield from fresh(_landing_pdf_urls(http, page, misses, blocked))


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
        if content or _counts_as_miss(via):
            misses[src] = misses.get(src, 0) + 1
        if misses.get(src, 0) == MISS_LIMIT:
            log.info("%s returned no PDF %d times in a row; skipping it from now on", src, MISS_LIMIT)
        last = via if not content else "not_a_pdf"
        log.debug("PDF candidate failed %s: %s", url, last)
    return None, None, last


def settings_for(ctx, venue):
    """Merge the global `pdf:` settings with the venue's patterns, rewrites and extra blocked hosts."""
    g = ctx.cfg.get("pdf") or {}
    return {"patterns": list(venue.get("pdf_url_patterns") or []),
            "rewrites": list(venue.get("pdf_url_rewrites") or []),
            "alternatives": list(venue.get("pdf_url_alternatives") or []),
            "blocked_hosts": list(g.get("blocked_hosts", DEFAULT_BLOCKED_HOSTS))
            + list(venue.get("pdf_blocked_hosts") or []),
            "use_unpaywall": g.get("use_unpaywall", True),
            "use_landing_page": venue.get("pdf_use_landing_page", g.get("use_landing_page", True))}


class OpenPDF(Fetcher):
    """A free PDF via Unpaywall, URL patterns or the publisher's landing page."""

    name = "open_pdf"

    def can_try(self, meta, venue):
        if meta.get("doi") or meta.get("landing_url"):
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
