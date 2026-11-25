"""NCBI E-utilities efetch for PMC full text (JATS XML). Usually much faster than Europe PMC's
fullTextXML endpoint. Only open access articles come back with a <body>."""

import logging

log = logging.getLogger(__name__)
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


def pmc_xml(http, pmcid, email):
    num = str(pmcid).upper().replace("PMC", "")
    r = http.get(EFETCH, params={"db": "pmc", "id": num, "retmode": "xml",
                                 "tool": "mi_corpus", "email": email}, retries=2)
    if r is None or not r.ok:
        log.debug("efetch %s -> %s", pmcid, None if r is None else r.status_code)
        return None
    if b"<article" not in r.content or b"<body" not in r.content:
        return None
    return r.content
