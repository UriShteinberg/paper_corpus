"""Eligibility rules: which papers belong in the corpus.

There are two checkpoints:

  prefilter   BEFORE download, on metadata only (cheap). Sets `eligible` and `prefilter_reason`.
  postfilter  AFTER download and parsing, on the text itself. Decides accepted vs rejected.

The word lists and patterns are data, not code: they come from the `rules:` section of config.yaml
(DEFAULT_RULES below is used for anything not set there), and a venue can override any of them with its own
`rules:` block. For example, a machine learning venue without abstracts in its listing could set
`rules: {require_abstract: false}`.

The rules run in a fixed order and the FIRST rule that matches decides the recorded reason. So a 2019 review
is recorded as `out_of_year_range`, not as a review.
"""

import functools
import re

from .records import meta_abstract

DEFAULT_RULES = {
    # Publication types (as listed by the listing source, e.g. PubMed's) that are never original research
    "exclude_pub_types": [
        "review", "systematic review", "meta-analysis", "scoping review", "editorial", "comment",
        "letter", "news", "published erratum", "retraction of publication", "retracted publication",
        "expression of concern", "preprint", "biography", "interview", "guideline", "practice guideline",
        "congress", "introductory journal article",
    ],
    # Article types written inside the full text (JATS article-type, mapped Elsevier subtypes)
    "exclude_article_types": [
        "review-article", "systematic-review", "editorial", "letter", "correction", "retraction",
        "news", "article-commentary", "commentary", "book-review", "reply", "obituary", "announcement",
        "meeting-report", "product-review", "abstract", "discussion", "addendum", "expression-of-concern",
        "introduction", "in-brief", "calendar", "other",
    ],
    # The publisher's section heading (e.g. JMIR "Viewpoint", npj "Comment"). "Research Letter" is allowed.
    "subject_deny": (r"\b(review|perspective|viewpoint|comment|commentary|editorial|correspondence|health policy|"
                     r"policy|tutorial|opinion|news|erratum|correction|(?<!research )letter|essay|obituary|series|"
                     r"debate)\b"),
    # Titles that announce a review. "Retrospective review of..." and "chart review" are NOT matched.
    "title_deny": (r"\b(systematic review|scoping review|literature review|narrative review|umbrella review|"
                   r"rapid review|integrative review|critical review|mapping review|state[- ]of[- ]the[- ]art review|"
                   r"review of reviews|overview of reviews|meta-analys[ie]s)\b"
                   r"|:\s*an? (brief |comprehensive |critical |narrative )?review\b"
                   r"|^an? (brief |comprehensive |critical |narrative )?review of\b"),
    # Original research always has an abstract; letters, comments and news usually don't
    "require_abstract": True,
    # Regex on the paper's official page address; matching papers are excluded (e.g. a track's URL part)
    "exclude_url_pattern": None,
}

_ROMAN = re.compile(r"^[ivxlcdm]+$", re.I)


@functools.lru_cache(maxsize=64)
def _rx(pattern):
    return re.compile(pattern, re.I)


def effective_rules(cfg, venue):
    """The rules for one venue: config-wide rules, then the venue's own `rules:` overrides on top."""
    out = dict(DEFAULT_RULES)
    out.update(cfg.get("rules") or {})
    out.update(venue.get("rules") or {})
    return out


def title_says_review(title, rules=None):
    """True if the title announces a review (systematic, scoping, ': a review', meta-analysis...)."""
    return bool(_rx((rules or DEFAULT_RULES)["title_deny"]).search(title or ""))


def page_count(pages):
    """Number of pages from a page range string. '123-127' -> 5; abbreviated '1234-8' -> 5; 'e123' -> 1.

    Returns None when the range can't be read (e.g. Roman numerals 'vii-viii').
    """
    if not pages:
        return None
    m = re.match(r"^\s*([A-Za-z]*)(\d+)\s*[-–]\s*([A-Za-z]*)(\d+)\s*$", pages)
    if m:
        a, b = int(m.group(2)), int(m.group(4))
        if b < a:  # abbreviated "1234-8" means 1234-1238
            b = int(str(a)[: len(str(a)) - len(str(b))] + str(b))
        return b - a + 1
    if re.match(r"^\s*[A-Za-z]?\d+\s*$", pages):
        return 1
    return None


def record_year(meta, venue):
    """Which year a paper counts for, according to the venue's `year_rule`:

    pub_year    the publication year from the listing (journals)
    volume      the volume field IS the year, e.g. "2023" (AMIA proceedings)
    volume_map  look the volume up in the venue's `volumes:` map (book series shared by many conferences,
                e.g. Studies in Health Technology and Informatics vol 316 = MIE 2024). Unlisted volume -> None.
    """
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


def prefilter(meta, venue, years, rules=None, fetchers=()):
    """Decide eligibility from metadata alone. Returns (ok, reason, year).

    Order (first match wins):
      1. year can't be determined                    -> wrong_volume_or_no_year
      2. year outside the configured range           -> out_of_year_range
      3. an excluded publication type                -> pubtype:<type>
      4. the title announces a review                -> title_says_review
      4b. the official page address matches exclude_url_pattern (e.g. a datasets track) -> excluded_track
      5. no abstract (if require_abstract)           -> no_abstract
      6. none of the venue's full-text fetchers can even try this paper
         (e.g. PMC needs an open access PMCID)       -> the first fetcher's reason (no_pmcid, not_open_access, no_doi)
      7. only for venues with `min_pages`: front matter (Roman page numbers) -> front_matter,
         fewer pages than min_pages                  -> short_<n>_pages
    """
    rules = rules or DEFAULT_RULES
    year = record_year(meta, venue)
    if year is None:
        return False, "wrong_volume_or_no_year", None
    if not (years[0] <= year <= years[1]):
        return False, "out_of_year_range", year
    types = {t.lower() for t in meta.get("pub_types") or []}
    hit = types & {t.lower() for t in rules["exclude_pub_types"]}
    if hit:
        return False, f"pubtype:{sorted(hit)[0]}", year
    if title_says_review(meta.get("title"), rules):
        return False, "title_says_review", year
    if rules.get("exclude_url_pattern") and _rx(rules["exclude_url_pattern"]).search(meta.get("landing_url") or ""):
        return False, "excluded_track", year
    if rules.get("require_abstract", True) and not meta_abstract(meta):
        return False, "no_abstract", year
    if fetchers:
        first_reason = None
        for f in fetchers:
            ok, why = f.can_try(meta, venue)
            if ok:
                break
            first_reason = first_reason or why
        else:
            return False, first_reason, year
    if "min_pages" in venue:
        pages = meta.get("pages") or ""
        if pages and _ROMAN.match(pages.split("-")[0].strip()):
            return False, "front_matter", year
        n = page_count(pages)
        if n is not None and n < int(venue.get("min_pages") or 0):
            return False, f"short_{n}_pages", year
    return True, "", year


def postfilter(doc, min_words, rules=None):
    """Decide on the parsed text. Returns (ok, reason).

    Rejects: an excluded article type, an excluded section heading (subject), a review title (titles found
    in the full text can differ from the listing's), or a body shorter than min_words.
    """
    rules = rules or DEFAULT_RULES
    at = (doc.get("article_type") or "").lower()
    if at in {t.lower() for t in rules["exclude_article_types"]}:
        return False, f"article_type:{at}"
    deny = _rx(rules["subject_deny"])
    for s in doc.get("subjects") or []:
        if deny.search(s):
            return False, f"subject:{s}"
    if title_says_review(doc.get("title"), rules):
        return False, "title_says_review"
    if doc.get("n_words", 0) < min_words:
        return False, f"too_short_{doc.get('n_words', 0)}_words"
    return True, ""
