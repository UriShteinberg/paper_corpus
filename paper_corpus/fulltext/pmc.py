"""PubMed Central (PMC) full text as JATS XML, the cleanest source there is.

Only papers in PMC's open access subset may be downloaded by programs, so this fetcher only tries papers whose
metadata shows a PMCID and an open access flag. Two official APIs serve the same XML:

  1. NCBI E-utilities `efetch` (fast; the main route). Only open access papers come back with a <body>.
  2. Europe PMC `fullTextXML` (slower; the backup).

The PMC and Europe PMC *websites* are never scraped: their terms forbid bulk download outside the APIs.
"""

import logging

from ..sources import europepmc
from .base import Fetcher, Got, Miss

log = logging.getLogger(__name__)
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


def ncbi_xml(http, pmcid, email):
    """JATS XML for one PMCID via NCBI efetch, or None if it has no open access body."""
    num = str(pmcid).upper().replace("PMC", "")
    r = http.get(EFETCH, params={"db": "pmc", "id": num, "retmode": "xml",
                                 "tool": "paper_corpus", "email": email}, retries=2)
    if r is None or not r.ok:
        log.debug("efetch %s -> %s", pmcid, None if r is None else r.status_code)
        return None
    if b"<article" not in r.content or b"<body" not in r.content:
        return None
    return r.content


class PMC(Fetcher):
    """Open access JATS XML from PubMed Central (NCBI efetch first, Europe PMC as backup)."""

    name = "pmc"

    def can_try(self, meta, venue):
        if meta.get("pmcid") and meta.get("is_open_access"):
            return True, ""
        return False, ("not_open_access" if meta.get("pmcid") else "no_pmcid")

    def fetch(self, ctx, meta, venue):
        xml = ncbi_xml(ctx.http, meta["pmcid"], ctx.cfg["contact_email"])
        if xml is not None:
            return Got("jats", xml, "ncbi_efetch")
        xml = europepmc.fulltext_xml(ctx.http, meta["pmcid"])
        if xml is not None:
            return Got("jats", xml, "europepmc")
        return Miss("no_fulltext_xml")
