# Changelog

Each version fixed a real problem met while building the November 2026 corpus. The reasons are kept here because
they explain most design decisions in the code.

## v2.0.5 (December 2026)
- **A 429 ("too many requests") now pauses every worker's requests to that site.** Before, only the worker that
  got the answer slept, while the other parallel workers kept asking; arXiv answered 429 to 30 of about 150
  searches in the 400-paper smoke test. The pause is 20, 40, 60, 80 s (or the site's Retry-After).
- arXiv interval 4 s (arXiv asks for at least 3).

## v2.0.4 (December 2026)
- **New fetcher `arxiv`** (fulltext/arxiv.py), last in every ML venue's chain: arXiv API title search (exact
  phrase), accepted only if the title matches and the first author's family name is among the authors, then
  the PDF from export.arxiv.org (3 s between requests). Marked `via: arxiv`.
- **ICLR 2020–2025 from arXiv.** OpenReview answers every program, its API servers included, with
  "ChallengeRequiredError" (a browser check), so OpenReview is blocked in the config and never contacted.
  The `pdf_url_alternatives` setting from v2.0.3 stays available but is no longer used for ICLR.
- KDD, ICDM and IJCAI papers without an Unpaywall copy now also get the arXiv search.

## v2.0.3 (December 2026)
Fixes from the first ML smoke test (200 papers): every ICLR 2020–2025 and every older PMLR paper failed.
- **"Not found" no longer skips a whole site.** Newer PMLR volumes keep their PDFs on GitHub, so the computed
  proceedings.mlr.press address gave 404 for them; after 5 such answers the site was skipped for the run,
  which blocked exactly the older volumes that ARE on proceedings.mlr.press. Only refusals (403, 429, no
  answer, not a PDF) count now.
- **PMLR venues (ICML, UAI, CHIL, ML4H) use the paper page's citation_pdf_url** instead of a computed address.
- **ICLR:** 2026 is on proceedings.iclr.cc (computed address, like NeurIPS). For 2020–2025, openreview.net
  refuses scripted PDF downloads (403); OpenReview's API servers are tried instead, its documented route
  for programs. New venue setting `pdf_url_alternatives` (each matching rule gives a separate try).

## v2.0.2 (December 2026)
- **dblp dump reader lost about 40% of the papers.** In dblp.xml one record often ends and the next begins on
  the same line (`</inproceedings><inproceedings key=...>`); the reader ignored the rest of that line, so a
  wanted record right after another wanted record was skipped (NeurIPS 2020: 1,057 of about 1,900 papers).
  The rest of each line is now read too, and cached indexes from the old reader are rebuilt automatically.
  Found by comparing the counts with the official acceptance numbers.
- ML4H 2019–2020 (a NeurIPS workshop then) are listed under conf/nips/ in dblp; added to the venue.

## v2.0.1 (December 2026)
- **dblp lists come from dblp's XML snapshot** (`dblp_dump` in config_ml.yaml). The first smoke test found that
  dblp.org now answers programs with a browser check (Anubis) instead of data, so every `enumerate` search
  failed. dblp publishes the whole database as a monthly file with a DOI for bulk use; it is downloaded once in
  a browser and read locally (line by line, no DTD needed), with a cached index. The live API stays as a
  fallback, and a browser-check answer now says so plainly instead of "page failed".
- Anubis challenge pages are recognised as bot protection by the HTTP client.

## v2.0.0 (December 2026)
The ML venues phase: a second corpus of about 30,000 papers from general ML/AI venues, in `config_ml.yaml`.
- **New listing source: dblp** (`sources/dblp.py`). Reads whole proceedings tables of contents through the dblp
  search API, page by page, and fails loudly if a table of contents comes back incomplete. Skips front matter and
  editorships; removes dblp's author disambiguation numbers.
- **`config_ml.yaml`:** NeurIPS, ICML, ICLR, AAAI, KDD, ICDM, IJCAI, UAI, CHIL and ML4H, 2020–2026.
- **PDF addresses from the paper page:** `pdf_url_rewrites` (plain or `re:` regular expression) turn the official
  page from dblp into the PDF address, so most ML papers need one request. New record field `landing_url`.
- **Publisher blocks per venue:** `pdf_blocked_hosts`, `pdf_use_landing_page: false`. A blocked official page is
  no longer replaced by its doi.org link (which leads to the same publisher), and a page that redirects to a
  blocked site is not used.
- **arXiv links go to export.arxiv.org**, arXiv's address for automated access (3 seconds between requests).
- **Landing page misses are counted per site** (or per DOI prefix), so one publisher's failures no longer stop
  page lookups for every other venue.
- **Recent first:** `year_weights` (smooth weighted round-robin) puts about 75% 2024–2026 papers at the head of
  each venue's queue.
- **Main text only:** `max_pdf_pages` cuts the PDF before GROBID; `main_text_only` drops sections from the first
  appendix, supplementary or checklist section on (GROBID section numbers are now kept, so "A", "B.2" are
  recognised). New record field `appendix_sections_dropped`.
- **New rule `exclude_url_pattern`** (reason `excluded_track`), e.g. the NeurIPS Datasets & Benchmarks track.
- **PDF papers keep the official title** from the listing; GROBID's is kept as `title_extracted`.
- **Parallel `fetch`** (`fetch_workers`): several papers in flight, same venue balance, rate limits per website
  are now thread-safe; Ctrl+C keeps finished papers and returns the rest to the queue.
- **`require_grobid`:** `fetch` refuses to start without GROBID. **`keep_pdfs: false`** keeps only the TEI;
  `reparse` can re-read GROBID papers from TEI alone.
- **Per-config local files:** for any config other than `config.yaml`, `local.yaml` contributes only
  `contact_email`, `grobid` and `brightdata`; `local_<name>.yaml` (e.g. `local_ml.yaml`) overrides the rest.
- 14 new offline tests (81 in total).

## v1.3.0 (December 2026)
Fixes from the GROBID trial on MEDINFO/MIE papers.
- **GROBID reader: text swallowed by a copyright box is rescued.** GROBID sometimes treated the IOS Press
  copyright box as a figure and pulled the following section into it (MIE 2026 shti260480 lost its Methods).
  Body text inside a non-table figure is now kept if it isn't a caption.
- **Furniture headings dropped.** Copyright lines and "Figure 1:" used as section headings are dropped; their
  paragraphs are kept.
- **Notices stripped from body text:** copyright and open access notices, DOI stamps and corresponding-author
  footnotes.
- **PDF papers use the official abstract.** GROBID sometimes kept only part of it. The extracted one is kept as
  `abstract_extracted` and used by `validate`'s wrong-paper check.
- **`reparse` also re-reads papers already parsed with GROBID,** from their cached TEI, with no new GROBID calls.
- **`validate`:** the DOI-stamp check now applies to PDF texts only. XML bodies legitimately cite DOIs from the
  same journal: 12 JAMIA and 2 Lancet false alarms.

## v1.2.0 (December 2026)
Fixes found by the first `validate` run on the 10,907-paper corpus.
- **JATS inline formulas:**
  - Now kept as compact LaTeX (`\alpha_i`).
  - Before, Springer/BMC formulas came out with their full LaTeX preamble plus a MathML copy. That produced
    long garbage tokens in about 300 BMC and npj papers, which were flagged as garbled.
- **JATS references inside `<citation-alternatives>`** are now found (npj and others showed no references).
- **`reparse --xml`:** re-parses every journal paper from the cached XML, offline, after a parser fix.
- **`books --replace-direct`:** replaces MEDINFO/MIE papers taken from repository copies with the published
  version cut from the volume. One repository served the wrong paper's PDF (MIE 2026 shti260708 held MIE 2024
  shti240451).
- **`validate`:** `text_mismatch` also fires when the file's own abstract differs from the official abstract, or
  when the text carries another paper's DOI stamp from the same series.

## v1.1.0 (December 2026)
- New `validate` command to estimate the corpus junk rate:
  - Automatic checks on every paper: duplicates and near-duplicates, empty or garbled text, non-English text,
    text that doesn't match the paper, page-header and table residue, eligibility hints.
  - A stratified hand-check sample.
  - `--score`: the junk rate x with a 95% confidence interval, and how often each flag really meant junk.

## v1.0.0 (December 2026): `paper_corpus`, the general version
- **Venue-independent structure:**
  - Listing sources (`sources/`), full-text fetchers (`fulltext/`) and parsers (`parsers/`) are plugins chosen
    per venue in `config.yaml`.
  - The pipeline no longer contains any venue- or site-specific code.
- **Config-driven rules:** the eligibility word lists and patterns moved from code into the `rules:` section, with
  per-venue overrides.
- **Configurable proceedings routes:**
  - The whole-volume splitter (`books`) works for any series configured with `volume_files` (DOI pattern,
    download URL, file name).
  - PDF URL patterns are per venue (`pdf_url_patterns`).
- **Config checking:** every venue is checked at start-up, with readable error messages. Old v0.5 venue blocks
  (`query`/`route`/`fallback`) are upgraded automatically.
- **GROBID:**
  - New `grobid-trial` command compares GROBID with PyMuPDF on cached PDFs and writes a report.
  - `reparse` sends PDFs to GROBID in parallel (`grobid.workers`), keeps each paper's source URL, and can be
    stopped with Ctrl+C and resumed.
- **Generic IDs:** papers without a DOI, PMCID or PMID can use the listing source's own ID (`source_id`), which
  ML venues need.
- **Per-run memory** (refused API keys, failing PDF sources, search cache) lives in `ctx.memo` instead of module
  globals.
- **Compatibility:**
  - Same state database, parsed records and export format as mi_corpus v0.5.3.
  - Verified on identical inputs: every row, parsed paper and export file matches.
  - An existing `work/` folder can be used directly.

## mi_corpus v0.5.3 (25 Nov 2026)
- `books`: each volume PDF first identifies its own volume and only cuts papers of that volume. Wrong matches from
  v0.5.2 are undone (status `failed`, reason `book_mismatch_reset`).
- The title check ignores common words. This fixed papers from another volume matched through generic title words.

## mi_corpus v0.5.2 (25 Nov 2026)
- A search that returns all its pages, but up to 3% fewer records than Europe PMC announced, counts as complete.
  Europe PMC's announced totals run slightly high.

## mi_corpus v0.5.1 (25 Nov 2026)
- **Europe PMC search:**
  - Pages of 500 records, up to 3 minutes each, 3 retries per page.
  - An incomplete search now stops that venue with a clear error and keeps its earlier data.
- A partial result is never saved as complete again. One had silently dropped npj Digital Medicine 2020–2023.

## mi_corpus v0.5 (25 Nov 2026): scale-up to 10,000
- **Scope:** years 2020–2026. New open access venues: JAMIA Open, JMIR Medical Informatics, BMC Medical
  Informatics and Decision Making. MEDINFO/MIE 2-page short papers included.
- **Whole-volume route for MEDINFO/MIE (`books`),** because IOS Press blocks per-paper downloads by scripts.
- **GROBID `reparse`** added.
- **Personal settings in `local.yaml`,** so updates never overwrite them.
- **PMC and Europe PMC websites blocked as PDF sources,** because their terms forbid it.
- **Provenance export** (`candidates.csv`, `audit_sample.csv`).

## mi_corpus v0.4
- Only open access PMC papers are queued. JAMIA's other papers always failed, slowly.
- NCBI efetch became the main full-text route (much faster than Europe PMC); Europe PMC is the backup.
- After the first Elsevier refusal, Elsevier is skipped for the rest of the run.

## mi_corpus v0.3
- A PDF source that answers 5 times in a row without a PDF is skipped for the rest of the run. Papers without an
  open copy now fail in about a second instead of tens of seconds.

## mi_corpus v0.2 (after the first smoke test)
- **AMIA disabled:** not in PMC's open access subset, and PMC forbids bulk downloads from its website.
- **Elsevier API fallback** for The Lancet Digital Health.
- **Faster failures:**
  - 10 s connect and 30 s read timeouts.
  - Hosts that block 3 times in a row are skipped.
- **Narrower review-title rule:** "Retrospective review of..." and chart reviews are research, not reviews.

## mi_corpus v0.1 (21 Nov 2026)
- First version: 6 venues, 2024–2026, 1,000 papers.
