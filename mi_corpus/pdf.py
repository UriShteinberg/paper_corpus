"""PDF route (MEDINFO, MIE): find the open PDF for a DOI, then extract text with GROBID
(if a local GROBID server runs) or PyMuPDF as a fallback."""

import logging
import re

from .util import norm, parse_xml, text_of

log = logging.getLogger(__name__)

_META_PDF = [
    re.compile(rb'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']', re.I),
    re.compile(rb'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']', re.I),
]


BLOCKED_HOSTS = {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov",
                 "europepmc.org", "www.europepmc.org"}


def _landing_pdf_urls(http, doi):
    if getattr(http, "pdf_misses", {}).get("landing", 0) >= MISS_LIMIT:
        return
    landing, final_url, _ = http.fetch_robust(f"https://doi.org/{doi}")
    if not landing or b"citation_pdf_url" not in landing:
        m = http.__dict__.setdefault("pdf_misses", {})
        m["landing"] = m.get("landing", 0) + 1
        if m["landing"] == MISS_LIMIT:
            log.info("publisher landing pages gave no PDF link %d times in a row; skipping them", MISS_LIMIT)
        return
    if not landing:
        return
    for pat in _META_PDF:
        m = pat.search(landing)
        if m:
            u = m.group(1).decode("utf-8", "ignore").replace("&amp;", "&")
            if u.startswith("/"):
                from urllib.parse import urljoin
                u = urljoin(final_url, u)
            yield u


def candidate_pdf_urls(http, doi, email):
    """Lazily yield PDF URLs, cheapest first: Unpaywall OA links, known URL patterns for
    Studies in Health Technology and Informatics, then the publisher landing page."""
    seen = set()

    def fresh(urls):
        from urllib.parse import urlparse
        for u in urls:
            if urlparse(u).netloc.lower() in BLOCKED_HOSTS:
                continue   # PMC/Europe PMC forbid automated downloads from their websites
            if u not in seen:
                seen.add(u)
                yield u

    data = http.get_json(f"https://api.unpaywall.org/v2/{doi}", params={"email": email})
    if data:
        locs = [data.get("best_oa_location")] + list(data.get("oa_locations") or [])
        yield from fresh(loc["url_for_pdf"] for loc in locs if loc and loc.get("url_for_pdf"))
    yield from fresh([f"https://journals.sagepub.com/doi/pdf/{doi}?download=true",
                      f"https://ebooks.iospress.nl/pdf/doi/{doi}"])
    yield from fresh(_landing_pdf_urls(http, doi))


MISS_LIMIT = 5  # a source that answers 5 times in a row without a PDF is skipped for the rest of the run


def _source(url):
    from urllib.parse import urlparse
    return "landing" if url.startswith("https://doi.org/") else urlparse(url).netloc


def get_pdf(http, doi, email):
    """Return (pdf_bytes, url, via) or (None, None, reason)."""
    misses = http.__dict__.setdefault("pdf_misses", {})
    last = "no_candidates"
    for url in candidate_pdf_urls(http, doi, email):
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


# ---------------- GROBID ----------------

def grobid_alive(http, base):
    try:
        r = http.s.get(f"{base}/api/isalive", timeout=5)
        return r.ok
    except Exception:
        return False


def grobid_tei(http, base, pdf_bytes):
    try:
        r = http.s.post(f"{base}/api/processFulltextDocument",
                        files={"input": ("paper.pdf", pdf_bytes, "application/pdf")},
                        data={"includeRawCitations": "1", "consolidateHeader": "0",
                              "consolidateCitations": "0"},
                        timeout=180)
    except Exception as e:
        log.warning("GROBID request failed: %s", e)
        return None
    return r.content if r.ok else None


def parse_grobid_tei(tei_bytes):
    root = parse_xml(tei_bytes)
    if root is None:
        return None
    doc = {"title": text_of(root.find(".//teiHeader//titleStmt/title")),
           "abstract": "\n".join(text_of(p) for p in root.findall(".//profileDesc/abstract//p")),
           "keywords": [text_of(t) for t in root.findall(".//profileDesc/textClass/keywords/term")],
           "sections": [], "references": []}
    body = root.find(".//text/body")
    if body is not None:
        for div in body.findall("div"):
            head = div.find("head")
            heading = text_of(head)
            n = (head.get("n") or "") if head is not None else ""
            level = n.rstrip(".").count(".") + 1 if n else 1
            paras = []
            for el in div:
                if el.tag == "p":
                    paras.append(text_of(el))
                elif el.tag == "list":
                    paras += ["- " + text_of(i) for i in el.findall("item")]
            paras = [p for p in paras if p]
            if heading or paras:
                doc["sections"].append({"heading": heading, "level": level, "text": "\n\n".join(paras)})
    for b in root.findall(".//back//listBibl/biblStruct"):
        raw = b.find("note[@type='raw_reference']")
        t = text_of(raw) if raw is not None else norm(" ".join(x.strip() for x in b.itertext() if x.strip()))
        if t:
            doc["references"].append(t)
    return doc


# ---------------- PyMuPDF fallback ----------------

_REFS = re.compile(r"\n\s*(References|REFERENCES|Bibliography)\s*\n")
_ABS = re.compile(r"Abstract[.:]?\s*(.+?)\n\s*(Keywords|Key words)", re.S | re.I)
_NOISE = re.compile(r"^(doi:10\.3233/SHTI|©\s*20\d\d|This article is published online with Open Access)", re.I)


def parse_pdf_pymupdf(pdf_bytes):
    try:
        import pymupdf
    except ImportError:  # older installs
        import fitz as pymupdf
    try:
        pdf = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        log.warning("PyMuPDF could not open PDF: %s", e)
        return None
    blocks = []
    for page in pdf:
        for b in page.get_text("blocks"):
            if len(b) > 6 and b[6] != 0:      # image block
                continue
            t = b[4].replace("-\n", "")
            t = norm(t.replace("\n", " "))
            if t and not _NOISE.match(t):
                blocks.append(t)
    text = "\n" + "\n".join(blocks) + "\n"
    refs = ""
    m = _REFS.search(text)
    if m:
        text, refs = text[:m.start()], text[m.end():]
    abstract = ""
    ma = _ABS.search(text)
    if ma:
        abstract = norm(ma.group(1))
        text = text[ma.end():]
    body = text.strip()
    if not body:
        return None
    return {"title": "", "abstract": abstract, "keywords": [],
            "sections": [{"heading": "", "level": 1, "text": body.replace("\n", "\n\n")}],
            "references": [norm(r) for r in refs.split("\n") if norm(r)]}
