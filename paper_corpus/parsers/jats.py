"""Parse JATS XML (the standard journal-article format used by PubMed Central) into a DOC.

JATS labels every part of an article, so extraction is exact:
  <article article-type="research-article">
    <front><article-meta>  title, abstract, keywords, license, article categories
    <body>   nested <sec> elements, each with a <title> and <p> paragraphs
    <back>   <ref-list> references, acknowledgements (dropped)

Figures, tables, display formulas, media and supplementary material are removed before the text is read,
keeping any sentence that continues after them. Inline formulas are kept as compact LaTeX. Graphical and
teaser abstracts are skipped.
"""

import copy
import re

from ..core.util import norm, parse_xml, remove_keep_tail, text_of

DROP_TAGS = {"fig", "fig-group", "table-wrap", "table-wrap-group", "table", "graphic", "inline-graphic",
             "media", "supplementary-material", "disp-formula", "disp-formula-group", "object-id"}
SKIP_ABSTRACT_TYPES = {"graphical", "teaser", "toc", "web-summary", "precis", "short", "editor"}
HEADING_GROUP_TYPES = {"heading", "display-channel", "article-type"}


_TEX_DOC = re.compile(r"\\begin\{document\}(.*?)\\end\{document\}", re.S)


def formula_text(f):
    """Compact text for an inline formula: its LaTeX without the document preamble and $ signs, e.g. '\\alpha_i'.

    Publishers often store each formula twice (<tex-math> and MathML) and Springer/BMC wrap the LaTeX in a full
    preamble (\\documentclass...\\usepackage...); reading the element as plain text then produced long garbage.
    Falls back to the MathML text when there is no LaTeX.
    """
    tex = f.find(".//tex-math")
    if tex is not None:
        t = "".join(tex.itertext())
        m = _TEX_DOC.search(t)
        if m:
            t = m.group(1)
        t = norm(t).strip("$ ").strip()
        if t:
            return t
    math = f.find(".//math")
    return text_of(math if math is not None else f)


def _clean(el):
    """A copy of `el` with every DROP_TAGS element removed (text after them kept) and inline formulas reduced
    to one compact LaTeX string."""
    el = copy.deepcopy(el)
    for bad in [e for e in el.iter() if isinstance(e.tag, str) and e.tag in DROP_TAGS]:
        remove_keep_tail(bad)
    for f in [e for e in el.iter() if isinstance(e.tag, str) and e.tag == "inline-formula"]:
        compact = formula_text(f)
        for child in list(f):
            f.remove(child)
        f.text = f" {compact} " if compact else " "
    return el


def _blocks(sec):
    """Text blocks directly inside a section (not inside its sub-sections). List items get a '- ' prefix."""
    out = []
    for child in sec:
        if not isinstance(child.tag, str) or child.tag in ("title", "label", "caption", "sec", "boxed-text"):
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
    """Depth-first walk: one entry per <sec> (and boxed text panel), level = nesting depth."""
    heading = text_of(sec.find("title"))
    if not heading and sec.tag == "boxed-text":
        heading = text_of(sec.find("caption/title"))
    entry = {"heading": heading, "level": level, "text": "\n\n".join(_blocks(sec))}
    sections.append(entry)
    for child in sec:
        if isinstance(child.tag, str) and child.tag in ("sec", "boxed-text"):
            _walk(child, level + 1, sections)


def _abstract(meta):
    """Structured abstracts become 'Background: ...' lines; graphical/teaser abstracts are skipped."""
    parts = []
    for ab in meta.findall("abstract"):
        if (ab.get("abstract-type") or "").lower() in SKIP_ABSTRACT_TYPES:
            continue
        ab = _clean(ab)
        secs = ab.findall("sec")
        if secs:
            for s in secs:
                title = text_of(s.find("title"))
                body = " ".join(_blocks(s))
                parts.append(f"{title}: {body}" if title else body)
        else:
            parts.extend(_blocks(ab))
    return "\n".join(p for p in parts if p)


def _heading_subjects(meta):
    """The publisher's section heading(s), e.g. 'Viewpoint' or 'Original Paper' (topic subjects ignored)."""
    cats = meta.find("article-categories")
    if cats is None:
        return []
    groups = cats.findall(".//subj-group")
    typed = [g for g in groups if (g.get("subj-group-type") or "").lower() in HEADING_GROUP_TYPES]
    out = []
    for g in typed or groups[:1]:
        for s in g.findall("subject"):
            t = text_of(s)
            if t:
                out.append(t)
    return out


def parse(xml_bytes):
    """JATS XML bytes -> DOC (see core/records.py), or None if the file has no article metadata."""
    root = parse_xml(xml_bytes)
    if root is None:
        return None
    if root.tag != "article":          # NCBI efetch wraps the article in <pmc-articleset>
        root = root.find(".//article")
        if root is None:
            return None
    meta = root.find(".//front/article-meta")
    if meta is None:
        return None
    doc = {
        "article_type": root.get("article-type"),
        "subjects": _heading_subjects(meta),
        "title": text_of(meta.find("title-group/article-title")),
        "abstract": _abstract(meta),
        "keywords": [text_of(k) for k in meta.findall(".//kwd-group/kwd") if text_of(k)],
        "license_url": None,
        "sections": [],
        "references": [],
    }
    lic = meta.find(".//permissions/license")
    if lic is not None:
        doc["license_url"] = next((v for k, v in lic.attrib.items() if k.endswith("href")), None)

    body = root.find("body")
    if body is not None:
        sections = []
        _walk(_clean(body), 0, sections)
        doc["sections"] = [s for s in sections if s["text"] or s["heading"]]
        # drop an empty level-0 placeholder when the body only holds <sec>s
        if doc["sections"] and doc["sections"][0]["level"] == 0 and not doc["sections"][0]["text"]:
            doc["sections"].pop(0)

    for ref in root.findall(".//back/ref-list/ref"):
        # citations can sit inside <citation-alternatives>, so search the whole <ref>
        cit = ref.find(".//mixed-citation")
        if cit is None:
            cit = ref.find(".//element-citation")
        if cit is None:
            cit = ref.find(".//citation")
        if cit is None:
            continue
        t = norm(" ".join(x.strip() for x in cit.itertext() if x.strip()))
        if t:
            doc["references"].append(t)
    return doc
