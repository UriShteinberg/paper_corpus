"""The two record shapes that flow through the pipeline. Every source and parser must produce these.

1. META: what a listing source knows about a paper *before* its text is downloaded. Produced by
   `sources.<x>.search()`, saved in the `meta_json` column, read again by `fetch`.

   Required for tracking:  at least one of doi / pmcid / pmid / source_id
   Used to find the PDF:   doi and/or landing_url
   Used by the rules:      pub_year, volume, pages, pub_types, title, abstract, pmcid, is_open_access
   Everything else is carried into the exported record. Missing values are None (or [] for lists).

2. DOC: what a parser makes of the downloaded text. Produced by `parsers.<x>.parse()`:

       {"title": str, "abstract": str, "keywords": [str],
        "sections": [{"heading": str, "level": int, "text": str}, ...],   # reading order
        "references": [str],
        "article_type": str | None,   # publisher's article type, used by postfilter
        "subjects": [str],            # publisher's section heading(s), used by postfilter
        "license_url": str | None}

   `pipeline.assemble()` then merges META and DOC into the exported record (see README, "Output fields").
"""

META_FIELDS = {
    "doi": None,                  # lowercased, e.g. "10.1038/s41746-024-01009-8"
    "pmid": None,                 # PubMed ID
    "pmcid": None,                # PubMed Central ID, e.g. "PMC11012345" (needed for PMC full text)
    "source_id": None,            # the listing source's own ID when there is no DOI (e.g. OpenReview forum ID)
    "title": None,
    "authors": [],                # ["First Last", ...]
    "journal": None,
    "journal_abbrev": None,
    "volume": None,
    "issue": None,
    "pages": None,                # "123-127", "e45678", ...
    "pub_year": None,             # int
    "first_publication_date": None,
    "abstract": None,             # abstract from the listing source
    "pub_types": [],              # e.g. ["Journal Article", "Review"]
    "keywords": [],
    "mesh": [],
    "license": None,
    "is_open_access": None,       # bool
    "cited_by_count": None,
    "landing_url": None,          # the paper's official page (e.g. from dblp); open_pdf starts from it
}


def empty_meta(**values):
    """A META dict with every field present, filled with the given values."""
    m = {k: (list(v) if isinstance(v, list) else v) for k, v in META_FIELDS.items()}
    m.update(values)
    return m


def meta_abstract(meta):
    """The listing source's abstract. Europe PMC records store it as 'abstract_epmc' (mi_corpus naming,
    kept so existing state databases keep working); other sources use 'abstract'."""
    return meta.get("abstract") or meta.get("abstract_epmc") or ""


def empty_doc():
    """A DOC with no content (used when a PDF yields no text at all)."""
    return {"title": "", "abstract": "", "keywords": [], "sections": [], "references": [],
            "article_type": None, "subjects": [], "license_url": None}
