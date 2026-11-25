"""Elsevier Article Retrieval API (used for The Lancet Digital Health papers not yet in PMC).
Needs a free personal key from dev.elsevier.com in the ELSEVIER_API_KEY environment variable.
Without institutional entitlement, the API returns full text only for open access articles,
which is all of The Lancet Digital Health."""

import logging
import os

from .jats import SKIP_ABSTRACT_TYPES
from .util import norm, parse_xml, remove_keep_tail, text_of

log = logging.getLogger(__name__)
API = "https://api.elsevier.com/content/article/doi/{doi}"
DROP = {"figure", "table", "display", "float-anchor", "e-component", "label", "formula",
        "inline-figure", "link"}
# Elsevier document subtypes -> JATS-style article types used by filters.postfilter
SUBTYPES = {"fla": "research-article", "sco": "brief-report", "rev": "review-article", "edi": "editorial",
            "cor": "letter", "dis": "discussion", "err": "correction", "abs": "abstract", "ann": "announcement",
            "ssu": "other", "pnt": "other", "con": "other", "crp": "case-report", "brv": "book-review"}


def api_key():
    return os.environ.get("ELSEVIER_API_KEY")


_refused = {}   # set after the first auth refusal: later calls in the same run fail instantly


def fetch(http, doi):
    """Return (xml_bytes, reason)."""
    key = api_key()
    if not key:
        return None, "no_elsevier_api_key"
    if _refused:
        return None, _refused["reason"]
    r = http.get(API.format(doi=doi), params={"httpAccept": "text/xml"},
                 headers={"X-ELS-APIKey": key, "Accept": "text/xml"}, retries=2)
    if r is None:
        return None, "elsevier_request_failed"
    if r.status_code in (401, 403):
        _refused["reason"] = f"elsevier_unauthorized_{r.status_code}"
        log.warning("Elsevier API refused the key (%d); skipping Elsevier for the rest of this run",
                    r.status_code)
        return None, _refused["reason"]
    if not r.ok:
        return None, f"elsevier_http_{r.status_code}"
    if b"originalText" not in r.content:
        return None, "elsevier_no_fulltext"
    return r.content, ""


def _blocks(sec):
    out = []
    for child in sec:
        if not isinstance(child.tag, str) or child.tag in ("section-title", "section", "label"):
            continue
        if child.tag == "list":
            for li in child.findall("list-item"):
                t = text_of(li)
                if t:
                    out.append("- " + t)
        else:
            t = text_of(child)
            if t:
                out.append(t)
    return out


def _walk(sec, level, sections):
    entry = {"heading": text_of(sec.find("section-title")), "level": level, "text": "\n\n".join(_blocks(sec))}
    sections.append(entry)
    for child in sec:
        if isinstance(child.tag, str) and child.tag == "section":
            _walk(child, level + 1, sections)


def parse(xml_bytes):
    root = parse_xml(xml_bytes)
    if root is None:
        return None
    for bad in [e for e in root.iter() if isinstance(e.tag, str) and e.tag in DROP]:
        remove_keep_tail(bad)
    doc = {"title": text_of(root.find(".//coredata/title")), "abstract": "", "keywords": [],
           "sections": [], "references": [], "article_type": None, "subjects": []}
    parts = []
    for ab in root.iter("abstract"):
        cls = (ab.get("class") or "").lower()
        if cls in SKIP_ABSTRACT_TYPES or cls in ("graphical", "author-highlights", "teaser", "editor-highlights"):
            continue
        for s in ab.iter("abstract-sec"):
            title = text_of(s.find("section-title"))
            body = " ".join(text_of(p) for p in s.findall("simple-para"))
            if body:
                parts.append(f"{title}: {body}" if title else body)
        if parts:
            break
    doc["abstract"] = "\n".join(parts)
    subtype = text_of(next(root.iter("document-subtype"), None)).lower()
    doc["article_type"] = SUBTYPES.get(subtype, subtype or None)
    doc["keywords"] = [text_of(k) for k in root.iter("keyword") if text_of(k)]
    body = next(root.iter("body"), None)
    if body is not None:
        secs_root = body.find("sections")
        top = secs_root if secs_root is not None else body
        sections = []
        loose = [text_of(p) for p in top if isinstance(p.tag, str) and p.tag == "para"]
        if any(loose):
            sections.append({"heading": "", "level": 1, "text": "\n\n".join(t for t in loose if t)})
        for s in top.findall("section"):
            _walk(s, 1, sections)
        doc["sections"] = [s for s in sections if s["text"] or s["heading"]]
    for ref in root.iter("bib-reference"):
        t = norm(" ".join(x.strip() for x in ref.itertext() if x.strip()))
        if t:
            doc["references"].append(t)
    return doc
