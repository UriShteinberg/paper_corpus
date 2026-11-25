"""Parse JATS full-text XML (PMC / Europe PMC) into plain-text sections.
Figures, tables, display formulas and supplementary material are dropped."""

import copy

from .util import norm, parse_xml, remove_keep_tail, text_of

DROP_TAGS = {"fig", "fig-group", "table-wrap", "table-wrap-group", "table", "graphic", "inline-graphic",
             "media", "supplementary-material", "disp-formula", "disp-formula-group", "object-id"}
SKIP_ABSTRACT_TYPES = {"graphical", "teaser", "toc", "web-summary", "precis", "short", "editor"}
HEADING_GROUP_TYPES = {"heading", "display-channel", "article-type"}


def _clean(el):
    el = copy.deepcopy(el)
    for bad in [e for e in el.iter() if isinstance(e.tag, str) and e.tag in DROP_TAGS]:
        remove_keep_tail(bad)
    return el


def _blocks(sec):
    """Text blocks directly inside a sec (not inside nested secs)."""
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
    heading = text_of(sec.find("title"))
    if not heading and sec.tag == "boxed-text":
        heading = text_of(sec.find("caption/title"))
    entry = {"heading": heading, "level": level, "text": ""}
    sections.append(entry)
    paras = _blocks(sec)
    entry["text"] = "\n\n".join(paras)
    for child in sec:
        if isinstance(child.tag, str) and child.tag in ("sec", "boxed-text"):
            _walk(child, level + 1, sections)


def _abstract(meta):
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
    cats = meta.find("article-categories")
    if cats is None:
        return []
    groups = cats.findall(".//subj-group")
    typed = [g for g in groups if (g.get("subj-group-type") or "").lower() in HEADING_GROUP_TYPES]
    use = typed or groups[:1]
    out = []
    for g in use:
        for s in g.findall("subject"):
            t = text_of(s)
            if t:
                out.append(t)
    return out


def parse_jats(xml_bytes):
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
        body = _clean(body)
        sections = []
        _walk(body, 0, sections)
        doc["sections"] = [s for s in sections if s["text"] or s["heading"]]
        # drop an empty level-0 placeholder when the body only holds <sec>s
        if doc["sections"] and doc["sections"][0]["level"] == 0 and not doc["sections"][0]["text"]:
            doc["sections"].pop(0)

    for ref in root.findall(".//back/ref-list/ref"):
        cit = ref.find("mixed-citation")
        if cit is None:
            cit = ref.find("element-citation")
        if cit is None:
            cit = ref.find("citation")
        if cit is None:
            continue
        t = norm(" ".join(x.strip() for x in cit.itertext() if x.strip()))
        if t:
            doc["references"].append(t)
    return doc
