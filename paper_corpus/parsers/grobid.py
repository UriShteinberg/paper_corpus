"""GROBID: machine-learning extraction of structure from scientific PDFs.

GROBID (https://github.com/grobidOrg/grobid) is a free server, usually run in Docker, that recognises a
paper's title, abstract, section headings, paragraphs, figures, formulas and references, and drops running
page headers and footers. It returns TEI XML:

    <TEI><teiHeader> title, abstract (profileDesc/abstract), keywords
         <text><body>
             <div><head n="1">Introduction</head><p>...</p><p>...</p></div>
             <div><head n="2.1">Data</head><p>...</p><formula>...</formula></div>
             <figure>...</figure>                  (outside the divs: ignored here)
         </body><back> <listBibl><biblStruct>...   (references)

This module only talks to a running server (config: grobid.url, default http://localhost:8070). See
docs/grobid_setup.md for starting it, and the `grobid-trial` command for comparing it with PyMuPDF.

Section level comes from the heading number: "2" -> 1, "2.1" -> 2, "2.1.3" -> 3; unnumbered headings are 1.
Only <p> paragraphs and <list> items inside a section are kept, so figures, tables, formulas and footnotes
are left out.
"""

import logging
import re

import requests

from ..core.util import norm, parse_xml, text_of

log = logging.getLogger(__name__)

_session = requests.Session()
_session.trust_env = False     # GROBID runs locally: never send these requests through a proxy


def alive(base):
    """True if a GROBID server answers at `base` (e.g. http://localhost:8070)."""
    if not base:
        return False
    try:
        return _session.get(f"{base}/api/isalive", timeout=5).ok
    except Exception:
        return False


def process(base, pdf_bytes, timeout=180):
    """Send one PDF to GROBID's full-text service. Returns TEI XML bytes, or None on failure.

    consolidateHeader/Citations=0: don't look metadata up online (we already have it, and it is slow).
    includeRawCitations=1: keep each reference's original text.
    """
    try:
        r = _session.post(f"{base}/api/processFulltextDocument",
                          files={"input": ("paper.pdf", pdf_bytes, "application/pdf")},
                          data={"includeRawCitations": "1", "consolidateHeader": "0", "consolidateCitations": "0"},
                          timeout=timeout)
    except Exception as e:
        log.warning("GROBID request failed: %s", e)
        return None
    if not r.ok:
        log.debug("GROBID answered %d", r.status_code)
        return None
    return r.content


# Page furniture GROBID sometimes treats as a heading or a "figure": publisher copyright boxes, open access
# notices, DOI stamps, corresponding-author footnotes. Each pattern is anchored on fixed wording, so it never
# reaches back into the sentence before it. (The volume title in front of the editors may remain: a few words.)
_FURNITURE_PATTERNS = [
    r"(?:[A-Z]\.\s?){1,3}[^\s.]+ et al\.\s*\(Eds\.\)\s*",                      # J. Mantas et al. (Eds.)
    r"©\s*\d{4}\s*[^.]*?\.(?=\s|$)",                                              # © 2024 The Authors.
    r"This article is published online with Open Access.*?\(CC BY[^)]*\)\.?",
    r"\bdoi:\s*10\.\d{4,9}/\S+",
    r"\d?\s*Corresponding Author:?[^@]{0,200}@[\w.\-]+\.[a-z]{2,}\.?",
]
_FURNITURE = re.compile("|".join(_FURNITURE_PATTERNS), re.I | re.S)
_CAPTION = re.compile(r"^(fig(ure)?|table|tab)\.?\s*\d", re.I)


def strip_furniture(text):
    """Remove copyright / open access / DOI-stamp / corresponding-author fragments from a piece of text."""
    return re.sub(r"\s{2,}", " ", _FURNITURE.sub(" ", text or "")).strip(" .;:")


def _is_furniture_heading(h):
    return bool(h) and (bool(_FURNITURE.search(h)) or bool(_CAPTION.match(h)) or "IOS Press" in h
                        or "(Eds.)" in h)


def parse(tei_bytes):
    """GROBID TEI XML bytes -> DOC (see core/records.py), or None if unreadable.

    Repairs two GROBID habits seen on IOS Press proceedings (December 2026 trial):
      * a copyright box swallowed as a "figure" together with the section that follows it: the text of a
        non-table figure is kept as body text if, after removing the furniture, it is not a caption and has
        25+ words
      * furniture used as a section heading (the copyright line, "Figure 1:"): the heading is dropped and its
        paragraphs are kept
    """
    root = parse_xml(tei_bytes)
    if root is None:
        return None
    doc = {"title": text_of(root.find(".//teiHeader//titleStmt/title")),
           "abstract": "\n".join(text_of(p) for p in root.findall(".//profileDesc/abstract//p")),
           "keywords": [text_of(t) for t in root.findall(".//profileDesc/textClass/keywords/term")],
           "article_type": None, "subjects": [], "license_url": None,
           "sections": [], "references": []}
    body = root.find(".//text/body")
    if body is not None:
        for el in body:
            if el.tag == "figure":
                if (el.get("type") or "") == "table":
                    continue
                rescued = strip_furniture(text_of(el))
                if len(rescued.split()) >= 25 and not _CAPTION.match(rescued):
                    doc["sections"].append({"heading": "", "level": 1, "text": rescued})
                continue
            if el.tag != "div":
                continue
            head = el.find("head")
            heading = text_of(head)
            n = (head.get("n") or "") if head is not None else ""
            level = n.rstrip(".").count(".") + 1 if n else 1
            if _is_furniture_heading(heading):
                heading, level = "", 1
            paras = []
            for c in el:
                if c.tag == "p":
                    paras.append(strip_furniture(text_of(c)) if _FURNITURE.search(text_of(c)) else text_of(c))
                elif c.tag == "list":
                    paras += ["- " + text_of(i) for i in c.findall("item")]
            paras = [p for p in paras if p]
            if heading or paras:
                sec = {"heading": heading, "level": level, "text": "\n\n".join(paras)}
                if n:
                    sec["number"] = n.rstrip(".")        # e.g. "2.1" or "A.3": used to recognise appendices
                doc["sections"].append(sec)
    for b in root.findall(".//back//listBibl/biblStruct"):
        raw = b.find("note[@type='raw_reference']")
        t = text_of(raw) if raw is not None else norm(" ".join(x.strip() for x in b.itertext() if x.strip()))
        if t:
            doc["references"].append(t)
    return doc
