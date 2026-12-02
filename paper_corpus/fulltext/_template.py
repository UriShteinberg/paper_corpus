"""TEMPLATE for a new full-text fetcher. Copy this file, rename the class, fill in both methods, register it.

Worked example: the ACL Anthology, which serves every paper's PDF at a predictable address. (Illustrative
only: this file is not registered and has not been run against the real site.)

Often no new fetcher is needed at all: if a site serves PDFs at a predictable URL, the built-in `open_pdf`
fetcher plus a `pdf_url_patterns` entry in config.yaml does the job, e.g.

    pdf_url_patterns: ["https://aclanthology.org/{source_id}.pdf"]

Write a fetcher only when the site needs something special (an API key, a two-step lookup, an XML API...).

Steps:
  1. Copy to fulltext/<name>.py and implement `can_try` and `fetch`.
  2. Register it in fulltext/__init__.py:   REGISTRY["<name>"] = MyFetcher()
  3. List it in a venue's `fulltext:` chain in config.yaml.
  4. If it returns a new `kind` of content, add a parser in parsers/ and a branch in parsers/__init__.py.

Rules of thumb:
  * `can_try` must not touch the network: it runs on every candidate during `enumerate`.
  * `fetch` returns Miss(reason) for ordinary failures instead of raising. Unexpected exceptions are caught by
    the pipeline and recorded as exception:<Type>, but a clear reason is far easier to act on.
  * Keep per-run memory (e.g. "this host refused us") in ctx.memo, not in module globals.
"""

from .base import Fetcher, Got, Miss


class ACLAnthologyExample(Fetcher):
    """Sketch: PDF from the ACL Anthology by its anthology ID (not registered, not tested)."""

    name = "acl_anthology_example"

    def can_try(self, meta, venue):
        return (True, "") if meta.get("source_id") else (False, "no_anthology_id")

    def fetch(self, ctx, meta, venue):
        url = f"https://aclanthology.org/{meta['source_id']}.pdf"
        content, final, via = ctx.http.fetch_robust(url)
        if content and content[:5] == b"%PDF-":
            return Got("pdf", content, via, final)
        return Miss(f"no_pdf:{via}")
