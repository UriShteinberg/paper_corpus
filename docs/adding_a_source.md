# Adding venues and sources

Every venue is described in `config.yaml` by three things:

| Question | Config key | Code that answers it |
|---|---|---|
| Which papers exist? | `listing: {source: ..., ...}` | a **listing source** in `sources/` |
| Where is each paper's text? | `fulltext: [fetcher, fetcher, ...]` | **full-text fetchers** in `fulltext/`, tried in order |
| How do I read that file? | (automatic, by file kind) | **parsers** in `parsers/` |

The pipeline, eligibility rules, state database, sampling, export and provenance never change when you add a venue.

---

## Level 1: a journal Europe PMC already covers (YAML only)

Most biomedical journals are indexed by Europe PMC. Open access ones deposit their full text in PubMed Central.

```yaml
  jbi:
    name: Journal of Biomedical Informatics
    listing: {source: europepmc, query: 'JOURNAL:"J Biomed Inform"'}   # or ISSN:"1532-0464"
    year_rule: pub_year
    fulltext: [pmc]
```
Then:
```bash
python -m paper_corpus enumerate
python -m paper_corpus status
```
Check the venue's rows in `status`. If most of its papers are excluded with `no_pmcid` or `not_open_access`, its
full text isn't open in PMC. You need another route (an open PDF, or a publisher API like `elsevier`), or the venue
isn't openly available.

To test a query before adding it, search it on europepmc.org: the website and the API use the same syntax.

## Level 2: PDFs at a predictable address (YAML only)

If a site serves each paper's PDF at an address built from its DOI or its own ID, the built-in `open_pdf` fetcher
covers it:

```yaml
    fulltext: [open_pdf]
    pdf_url_patterns: ["https://example-publisher.org/pdf/{doi}"]
```
`open_pdf` also asks Unpaywall for free copies and reads the publisher's landing page first, so many open access
venues work with `fulltext: [open_pdf]` alone. Venues whose proceedings come as whole-volume PDFs can use
`volume_files` (see the MEDINFO block in config.yaml and `fulltext/volumes.py`).

## Level 3: a new kind of source (one small class)

Needed when the papers aren't in Europe PMC at all, which is the case for most ML and AI venues.

| Venue family | Natural listing source | Natural full-text route |
|---|---|---|
| ICLR, NeurIPS, TMLR, some workshops | OpenReview API | `open_pdf` with `https://openreview.net/pdf?id={source_id}` |
| ACL, EMNLP, NAACL, TACL | ACL Anthology (published metadata files) | `open_pdf` with `https://aclanthology.org/{source_id}.pdf` |
| JMLR, PMLR (ICML, AISTATS, ...) | the proceedings' index pages / metadata | `open_pdf` with the PMLR URL pattern |
| arXiv categories | arXiv API (or the Kaggle/OAI metadata dump) | arXiv PDF (respect arXiv's bulk-access rules) |
| Any journal with a DOI | Crossref API (by ISSN) | `open_pdf` (Unpaywall) |

These are starting points to check when we get there, not tested routes. Each site's terms and APIs have to be
verified before writing the source.

### Step by step

1. **Listing source:** copy `sources/_template.py` to `sources/<name>.py`. Implement `search()` so that it yields one
   META dict per paper. Start from `core.records.empty_meta(...)`, so every field exists. Give each paper a `doi` or,
   failing that, a `source_id` (the site's permanent ID). Raise `SearchIncomplete` if the list can't be retrieved
   completely. Never return part of a list as if it were all of it.
2. **Register it** in `sources/__init__.py`:  `REGISTRY["openreview"] = OpenReview()`
3. **Full text:** usually `open_pdf` plus a URL pattern. Otherwise copy `fulltext/_template.py`, implement
   `can_try()` (metadata only, no network) and `fetch()` (returns `Got` or `Miss`), and register it in
   `fulltext/__init__.py`.
4. **Rules:** sources without PubMed publication types or abstracts may need a venue-level `rules:` override, e.g.
   `rules: {require_abstract: false}`, or a different `exclude_pub_types` list (e.g. `[workshop, tiny paper]`).
5. **Test offline:** copy the pattern of `tests/test_plugins.py`, which fakes a conference source and a PDF fetcher
   and runs them through the whole pipeline. Then try a real smoke test:
   ```bash
   python -m paper_corpus enumerate
   python -m paper_corpus fetch --target 10
   ```

### Rules of thumb
- Prefer official APIs and bulk metadata dumps over scraping web pages. Read the site's terms and robots.txt.
- Use `ctx.http` for every request. It applies rate limits, retries and block detection for you. Add a
  `rate_limits` entry for the new host in config.yaml.
- Keep per-run memory (e.g. "this host refused us") in `ctx.memo`, not in module globals.
- Fail loudly on incomplete listings (`SearchIncomplete`). Fail quietly and specifically on single papers
  (`Miss("reason")`): the reason ends up in `provenance/candidates.csv`.
