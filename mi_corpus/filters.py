"""Eligibility rules: original research only, no reviews, within the year range."""

import re

EXCLUDE_PUBTYPES = {
    "review", "systematic review", "meta-analysis", "scoping review", "editorial", "comment",
    "letter", "news", "published erratum", "retraction of publication", "retracted publication",
    "expression of concern", "preprint", "biography", "interview", "guideline", "practice guideline",
    "congress", "introductory journal article",
}
EXCLUDE_ARTICLE_TYPES = {
    "review-article", "systematic-review", "editorial", "letter", "correction", "retraction",
    "news", "article-commentary", "commentary", "book-review", "reply", "obituary", "announcement",
    "meeting-report", "product-review", "abstract", "discussion", "addendum", "expression-of-concern",
    "introduction", "in-brief", "calendar", "other",
}
SUBJECT_DENY = re.compile(
    r"\b(review|perspective|viewpoint|comment|commentary|editorial|correspondence|health policy|"
    r"policy|tutorial|opinion|news|erratum|correction|(?<!research )letter|essay|obituary|series|debate)\b",
    re.I)
TITLE_DENY = re.compile(
    r"\b(systematic review|scoping review|literature review|narrative review|umbrella review|"
    r"rapid review|integrative review|critical review|mapping review|state[- ]of[- ]the[- ]art review|"
    r"review of reviews|overview of reviews|meta-analys[ie]s)\b"
    r"|:\s*an? (brief |comprehensive |critical |narrative )?review\b"
    r"|^an? (brief |comprehensive |critical |narrative )?review of\b", re.I)
_ROMAN = re.compile(r"^[ivxlcdm]+$", re.I)


def page_count(pages):
    if not pages:
        return None
    m = re.match(r"^\s*([A-Za-z]*)(\d+)\s*[-–]\s*([A-Za-z]*)(\d+)\s*$", pages)
    if m:
        a, b = int(m.group(2)), int(m.group(4))
        if b < a:  # abbreviated "1234-8"
            b = int(str(a)[: len(str(a)) - len(str(b))] + str(b))
        return b - a + 1
    if re.match(r"^\s*[A-Za-z]?\d+\s*$", pages):
        return 1
    return None


def record_year(meta, venue):
    rule = venue.get("year_rule", "pub_year")
    if rule == "pub_year":
        return meta.get("pub_year")
    vol = str(meta.get("volume") or "").strip()
    if rule == "volume":
        return int(vol) if vol.isdigit() else None
    if rule == "volume_map":
        vols = {int(k): int(v) for k, v in (venue.get("volumes") or {}).items()}
        return vols.get(int(vol)) if vol.isdigit() else None
    raise ValueError(f"unknown year_rule {rule}")


def prefilter(meta, venue, years):
    """Decide eligibility from metadata alone. Returns (ok, reason, year)."""
    year = record_year(meta, venue)
    if year is None:
        return False, "wrong_volume_or_no_year", None
    if not (years[0] <= year <= years[1]):
        return False, "out_of_year_range", year
    types = {t.lower() for t in meta.get("pub_types") or []}
    hit = types & EXCLUDE_PUBTYPES
    if hit:
        return False, f"pubtype:{sorted(hit)[0]}", year
    if TITLE_DENY.search(meta.get("title") or ""):
        return False, "title_says_review", year
    if not meta.get("abstract_epmc"):
        return False, "no_abstract", year
    if venue.get("route") == "pmc":
        in_pmc_oa = bool(meta.get("pmcid")) and bool(meta.get("is_open_access"))
        if not in_pmc_oa and not (venue.get("fallback") and meta.get("doi")):
            return False, ("not_open_access" if meta.get("pmcid") else "no_pmcid"), year
    else:
        if not meta.get("doi"):
            return False, "no_doi", year
        pages = meta.get("pages") or ""
        if pages and _ROMAN.match(pages.split("-")[0].strip()):
            return False, "front_matter", year
        n = page_count(pages)
        if n is not None and n < int(venue.get("min_pages", 0)):
            return False, f"short_{n}_pages", year
    return True, "", year


def postfilter(doc, min_words):
    at = (doc.get("article_type") or "").lower()
    if at in EXCLUDE_ARTICLE_TYPES:
        return False, f"article_type:{at}"
    for s in doc.get("subjects") or []:
        if SUBJECT_DENY.search(s):
            return False, f"subject:{s}"
    if TITLE_DENY.search(doc.get("title") or ""):
        return False, "title_says_review"
    if doc.get("n_words", 0) < min_words:
        return False, f"too_short_{doc.get('n_words', 0)}_words"
    return True, ""
