"""arXiv: find the paper's arXiv copy by its title, and download that PDF.

Used as the LAST step of a venue's `fulltext:` chain, for papers whose official PDF can't be fetched:
  * ICLR 2020-2025: OpenReview now requires a browser check ("ChallengeRequiredError") for every PDF,
    even through its API servers;
  * KDD, ICDM, IJCAI: the publishers' sites are blocked until permission, and Unpaywall knows no copy.

How:
  1. One query to the arXiv API (https://info.arxiv.org/help/api/) for the exact title as a phrase:
         https://export.arxiv.org/api/query?search_query=ti:"<title words>"&max_results=5
  2. Accept a hit only if its title matches (same words, or nearly: SequenceMatcher ratio >= 0.93) AND the
     first author's family name appears among its authors. Otherwise Miss("arxiv_no_match").
  3. Download https://export.arxiv.org/pdf/<arXiv id> (export.arxiv.org is arXiv's address for programs).

arXiv's terms ask for one request every 3 seconds over one connection: config rate_limits gives
export.arxiv.org 3.0 seconds, and core/http.py sends requests to one host one at a time even with parallel
workers. config_ml.yaml uses 4 seconds for a margin, so each arXiv paper costs about 8 seconds; the rest of
the run continues in parallel. A "too many requests" answer (429) pauses every request to arXiv for 20-80 s.

The arXiv version may differ a little from the published one (a preprint or camera-ready); papers taken this way
have via = "arxiv" in the state database and the dataset, so they can be counted or excluded later.
"""

import re
import unicodedata
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher

from .base import Fetcher, Got, Miss

API = "https://export.arxiv.org/api/query"
ATOM = "{http://www.w3.org/2005/Atom}"


def _plain(text):
    """Lowercase ASCII words only: 'Löwe: A Résumé' -> 'lowe a resume'."""
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", t))


def _family(name):
    """Family name of 'Ada M. Lovelace' -> 'lovelace' (last word, plain)."""
    words = _plain(name).split()
    return words[-1] if words else ""


def parse_feed(xml_bytes):
    """arXiv Atom feed -> [{"id": "2101.00001", "title": ..., "authors": [...]}, ...]."""
    out = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return out
    for e in root.findall(f"{ATOM}entry"):
        aid = (e.findtext(f"{ATOM}id") or "").rsplit("/abs/", 1)[-1]
        aid = re.sub(r"v\d+$", "", aid)
        if not aid:
            continue
        out.append({"id": aid, "title": " ".join((e.findtext(f"{ATOM}title") or "").split()),
                    "authors": [a.findtext(f"{ATOM}name") or "" for a in e.findall(f"{ATOM}author")]})
    return out


def best_match(entries, title, authors):
    """The entry that is the same paper, or None. Needs a matching title AND the first author's family name."""
    want = _plain(title)
    first = _family(authors[0]) if authors else ""
    for e in entries:
        got = _plain(e["title"])
        if not got or (got != want and SequenceMatcher(None, got, want).ratio() < 0.93):
            continue
        if first and first not in {_family(a) for a in e["authors"]}:
            continue
        if not first and got != want:
            continue
        return e
    return None


class ArXiv(Fetcher):
    """Fallback fetcher: the arXiv copy of a paper, found by title and first author."""

    name = "arxiv"

    def can_try(self, meta, venue):
        return (True, "") if len(_plain(meta.get("title")).split()) >= 3 else (False, "no_title")

    def fetch(self, ctx, meta, venue):
        words = _plain(meta["title"])
        r = ctx.http.get(API, params={"search_query": f'ti:"{words}"', "max_results": 5}, timeout=(10, 60))
        if r is None or not r.ok:
            return Miss(f"arxiv_api_{'no_answer' if r is None else r.status_code}")
        hit = best_match(parse_feed(r.content), meta["title"], meta.get("authors") or [])
        if hit is None:
            return Miss("arxiv_no_match")
        url = f"https://export.arxiv.org/pdf/{hit['id']}"
        content, final, via = ctx.http.fetch_robust(url)
        if content and content[:5] == b"%PDF-":
            return Got("pdf", content, "arxiv", f"https://arxiv.org/abs/{hit['id']}")
        return Miss(f"arxiv_pdf_{via if not content else 'not_a_pdf'}")
