"""Parse Elsevier's full-text XML (from the Elsevier Article Retrieval API) into a DOC.

Elsevier uses its own tags (<ce:section>, <ce:para>, <ce:abstract-sec>...), but the result has the same shape
as the JATS parser's. The document subtype ('fla' = full-length article) is mapped to a JATS-style
article_type so the same postfilter rules apply.
"""

from ..core.util import norm, parse_xml, remove_keep_tail, text_of
from .jats import SKIP_ABSTRACT_TYPES

DROP = {"figure", "table", "display", "float-anchor", "e-component", "label", "formula",
        "inline-figure", "link"}
SUBTYPES = {"fla": "research-article", "sco": "brief-report", "rev": "review-article", "edi": "editorial",
            "cor": "letter", "dis": "discussion", "err": "correction", "abs": "abstract", "ann": "announcement",
            "ssu": "other", "pnt": "other", "con": "other", "crp": "case-report", "brv": "book-review"}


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
    sections.append({"heading": text_of(sec.find("section-title")), "level": level,
                     "text": "\n\n".join(_blocks(sec))})
    for child in sec:
        if isinstance(child.tag, str) and child.tag == "section":
            _walk(child, level + 1, sections)


def parse(xml_bytes):
    """Elsevier XML bytes -> DOC, or None if unreadable."""
    root = parse_xml(xml_bytes)
    if root is None:
        return None
    for bad in [e for e in root.iter() if isinstance(e.tag, str) and e.tag in DROP]:
        remove_keep_tail(bad)
    doc = {"title": text_of(root.find(".//coredata/title")), "abstract": "", "keywords": [],
           "sections": [], "references": [], "article_type": None, "subjects": [], "license_url": None}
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
