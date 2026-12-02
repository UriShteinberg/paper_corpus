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


def parse(tei_bytes):
    """GROBID TEI XML bytes -> DOC (see core/records.py), or None if unreadable."""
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
