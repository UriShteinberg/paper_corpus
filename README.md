# paper_corpus

[![tests](https://github.com/UriShteinberg/paper_corpus/actions/workflows/tests.yml/badge.svg)](https://github.com/UriShteinberg/paper_corpus/actions/workflows/tests.yml)

A configurable scraper that builds a **plain-text corpus of scientific papers** from open, permitted sources. For each
venue (journal or conference) it:
1. Lists every paper.
2. Keeps original research only.
3. Downloads the full text.
4. Splits it into clean sections (no figures or tables).
5. Saves it with its metadata and a full record of how each paper was selected.

It was built by Uri Shteinberg at Ben-Gurion University of the Negev (Shapira lab) for a project on AI-driven
scientific creativity, with Claude (Anthropic) as a coding assistant. Two configs are included:
- `config.yaml` reproduces the November 2026 medical informatics corpus: **10,907 papers from 8 venues, 2020 to
  2026** (Europe PMC listing, PubMed Central XML and proceedings PDFs).
- `config_ml.yaml` builds a **general ML/AI corpus of about 30,000 papers** from NeurIPS, ICML, ICLR, AAAI, KDD,
  ICDM, IJCAI, UAI, CHIL and ML4H, mostly 2024 to 2026 (dblp listing, PDFs from the official proceedings, GROBID).
  See [The ML venues](#the-ml-venues-in-config_mlyaml).

The code itself doesn't depend on any venue. Adding a venue that an existing source covers takes a few lines of
YAML, and adding a new kind of source takes one small plugin class.

**Design principles**
- **Only open, permitted routes.** It uses official APIs and open access copies only. It never scrapes paywalled
  content or websites whose terms forbid it.
- **Everything is traceable.** Every candidate paper is kept with the reason it was accepted, excluded or failed.
- **Every step can resume.** Stop any command at any time and rerun it; nothing is lost and nothing is redone.
- **Deterministic.** The same config and seed always select the same papers.

---

## Contents
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Project layout](#project-layout)
- [Configuration](#configuration)
- [The venues in config.yaml](#the-venues-in-configyaml)
- [The ML venues in config_ml.yaml](#the-ml-venues-in-config_mlyaml)
- [Adding venues](#adding-venues)
- [Better PDF text with GROBID](#better-pdf-text-with-grobid)
- [Output](#output)
- [Validating the corpus (junk rate)](#validating-the-corpus-junk-rate)
- [Commands](#commands)
- [Legal and ethical notes](#legal-and-ethical-notes)
- [Tests](#tests)
- [Known limitations](#known-limitations)
- [Data availability](#data-availability)
- [Version history](#version-history)
- [License and citation](#license-and-citation)

---

## Quick start

Requirements: Python 3.10 or newer, Linux, macOS or Windows with WSL, and about 2 GB of disk for 10,000 papers
including the raw cache. GROBID is optional.

```bash
git clone https://github.com/UriShteinberg/paper_corpus.git && cd paper_corpus
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
echo 'contact_email: "you@university.ac.il"' > local.yaml     # sent to the APIs as polite identification
```

Rebuild the corpus:
```bash
python -m paper_corpus enumerate          # list all candidates and apply the metadata rules (a few minutes)
python -m paper_corpus status             # check: every venue and year has rows
python -m paper_corpus books --download   # MEDINFO/MIE: fetch the whole proceedings volumes (see below)
python -m paper_corpus books              # cut the volumes into papers
python -m paper_corpus fetch              # everything else, up to target_total (hours; resumable)
python -m paper_corpus export             # write ./dataset
```
For a quick smoke test, run `python -m paper_corpus fetch --target 12` instead of the full `fetch`.

Some IOS Press volumes have to be downloaded by hand in a browser: `books --download` lists the ones it couldn't
fetch, and where to save them.

Optional API keys, set as environment variables:
- `ELSEVIER_API_KEY`: The Lancet Digital Health papers not yet in PubMed Central.
- `BRIGHTDATA_API_KEY` and `BRIGHTDATA_ZONE`: a paid fallback for bot-protected pages.

The corpus can be built without either.

---

## How it works

```
 config.yaml ──► enumerate ──► state.sqlite ──► books (whole volumes) ──┐
   venues        list papers    one row per      fetch (paper by paper) ┼──► parse ──► rules ──► export ──► dataset/
   rules         metadata       candidate                               │    sections   accept
                 rules                           reparse (GROBID) ──────┘                or reject
```

| Step | What it does |
|---|---|
| `enumerate` | Asks each venue's **listing source** for every paper in the year range (metadata only, no full text). Applies the metadata rules (year, publication type, review titles, abstract, "can any full-text route get it?"). Stores each candidate with `eligible` = 0/1 and a reason. Then sets a fixed, seeded **download order**. |
| `books` | For venues published as whole-volume PDFs: finds where each paper starts in the volume, checks it, cuts it out and parses it. |
| `fetch` | Takes papers in queue order and tries the venue's **full-text chain** (e.g. PubMed Central, then Elsevier). It parses the text, applies the text rules, and records `accepted`, `rejected` or `failed`. It keeps venues balanced and stops at `target_total`. |
| `reparse` | Re-extracts every PDF-based paper with GROBID, from the cache. |
| `export` | Writes the dataset folder from the accepted papers. |

**The state database** (`work/state.sqlite`) is the program's memory. Each candidate has two independent columns:
- `eligible` is set by `enumerate` from metadata.
- `status` is set when the text is processed:
  - `pending`: not processed
  - `accepted`
  - `rejected`: text obtained, rules said no
  - `failed`: no usable text

Every outcome is committed immediately, which is why every command can be stopped and rerun safely.

**What counts as original research** is decided in two places, both configurable in `config.yaml` under `rules:`:
1. **Before download (metadata):**
   - year in range
   - not an excluded publication type (reviews, editorials, comments, letters, errata...)
   - title doesn't announce a review ("...: a systematic review")
   - has an abstract
   - at least one full-text route can try it
   - for proceedings: not front matter, and at least `min_pages` pages
2. **After download (text):**
   - not an excluded article type
   - the publisher's section heading isn't Viewpoint, Comment, Perspective...
   - at least `min_words` words of body text

The rules run in a fixed order and the first match is recorded as the reason.

---

## Project layout

```
paper_corpus/
  config.yaml              venues, rules and settings (this reproduces the Nov 2026 corpus)
  local.yaml.example       copy to local.yaml for personal settings (email, overrides)
  requirements.txt
  paper_corpus/
    __main__.py            command line
    config.py              load config.yaml + local.yaml, fill defaults, check every venue
    grobid_trial.py        `grobid-trial`: compare GROBID with PyMuPDF on cached PDFs
    validate.py            `validate`: automatic junk checks + hand-check sample + junk-rate estimate
    core/                  venue-independent machinery
      pipeline.py          the steps: enumerate, fetch, reparse, export, status
      rules.py             eligibility rules (prefilter before download, postfilter after)
      state.py             the SQLite state database
      http.py              shared HTTP client: rate limits, retries, block detection, Bright Data
      records.py           the two record shapes every plugin produces (META, DOC)
      context.py, util.py
    sources/               LISTING SOURCES: "which papers exist?"
      europepmc.py         Europe PMC search API (biomedical journals and proceedings)
      _template.py         how to add one (example: OpenReview)
    fulltext/              FULL-TEXT FETCHERS: "where is this paper's text?"
      pmc.py               PubMed Central open access JATS XML (NCBI efetch, Europe PMC backup)
      elsevier.py          Elsevier Article Retrieval API
      open_pdf.py          free PDFs: Unpaywall, URL patterns, publisher landing pages
      volumes.py           whole proceedings volumes cut into papers (`books`)
      _template.py         how to add one (example: ACL Anthology)
    parsers/               raw file -> clean sections
      jats.py, elsevier_xml.py, grobid.py, pymupdf_text.py
  docs/
    grobid_setup.md        GROBID with Docker, step by step; reading the trial report
    adding_a_source.md     adding venues and sources, with examples
  tests/                   offline tests (no network): parsers, rules, config, fetchers, full runs, plugins
  CHANGELOG.md             history from the first prototype, with what each version fixed and why
```

---

## Configuration

`config.yaml` is commented line by line. Personal settings go in `local.yaml` next to it. It overrides any key and is
never overwritten by updates.

### General settings

| Key | Meaning |
|---|---|
| `contact_email` | Your address. APIs (Europe PMC, NCBI, Unpaywall) ask for one |
| `years` | `[first, last]`, inclusive. For proceedings: the conference year |
| `target_total` | `fetch` stops at this many accepted papers. Raise it and rerun to grow the corpus |
| `seed` | Fixes the sampling order. The same seed gives the same papers |
| `min_words` | Minimum body words (venues can override) |
| `max_failures_before_drop` | A venue failing this many times with zero successes is skipped for the run |
| `rules` | Eligibility word lists and patterns (see above). Venues can override with their own `rules:` |
| `grobid` | `url`, `workers` (parallel requests), `timeout` |
| `pdf` | `use_unpaywall`, `use_landing_page`, `blocked_hosts` (never download PDFs from these) |
| `rate_limits` | Minimum seconds between requests to the same host |
| `paths` | `work_dir` (cache, state, logs), `dataset_dir` (output), `books_dir` (volume PDFs) |

### Venue settings

```yaml
venues:
  npj_dm:                                   # the key used everywhere (folders, venue field)
    name: npj Digital Medicine
    listing: {source: europepmc, query: 'JOURNAL:"NPJ Digit Med"'}
    year_rule: pub_year                     # pub_year | volume | volume_map
    fulltext: [pmc]                         # fetchers to try, in order
```

| Key | Meaning |
|---|---|
| `listing` | `source` (a name from `sources/__init__.py`), plus that source's settings, e.g. `query` |
| `year_rule` | `pub_year`: publication year. `volume`: the volume number is the year. `volume_map`: look the volume up in `volumes: {316: 2024, ...}`. Unlisted volumes are skipped, which separates conferences sharing one book series |
| `fulltext` | Fetchers tried in order: `pmc`, `elsevier`, `open_pdf` (or your own) |
| `volume_files` | Whole-volume PDFs for `books`: `doi_pattern`, `download_url`, `manual_url`, `file_name` |
| `pdf_url_patterns` | URL templates for `open_pdf`, with `{doi}` or `{source_id}` |
| `min_pages`, `min_words` | Length limits for this venue |
| `rules` | Overrides of the global rules for this venue |
| `enabled: false` | Keep the venue in the file but skip it |

The config is checked when every command starts. A mistake stops the run with a message naming the venue and key,
e.g. `venue 'iclr': unknown fulltext fetcher 'ftp'. Known: elsevier, open_pdf, pmc`.

---

## The venues in config.yaml

| Venue | Listing | Full text | Nov 2026 result |
|---|---|---|---:|
| MIE (Medical Informatics Europe) | Europe PMC, SHTI volumes 270–336 | Whole proceedings volumes (`books`), then free repository copies | 2,489 |
| BMC Medical Informatics and Decision Making | Europe PMC | PubMed Central XML | 2,419 |
| npj Digital Medicine | Europe PMC | PubMed Central XML | 1,954 |
| JMIR Medical Informatics | Europe PMC | PubMed Central XML | 1,446 |
| MEDINFO | Europe PMC, SHTI volumes 290, 310, 329 | Whole proceedings volumes, then repository copies | 1,170 |
| JAMIA Open | Europe PMC | PubMed Central XML | 807 |
| JAMIA | Europe PMC | PubMed Central XML (open access subset only) | 513 |
| The Lancet Digital Health | Europe PMC | PubMed Central XML, then the Elsevier API | 109 |
| AMIA Annual Symposium | Europe PMC | *disabled*: not open access, no permitted route | – |

MEDINFO and MIE are published in one book series (*Studies in Health Technology and Informatics*), so the volume
number identifies the conference and its year. IOS Press blocks scripted per-paper downloads, but releases each
volume as one open access PDF, so `books` cuts the volumes into papers. Each paper is located with the page range
from its metadata and the DOI printed on its first page, and every cut is verified.

---

## The ML venues in config_ml.yaml

A second, separate corpus: run every command with `--config config_ml.yaml`. It uses its own folders
(`work_ml/`, `dataset_ml/`); from `local.yaml` it takes only `contact_email`, `grobid` and `brightdata`, and
`local_ml.yaml` can override anything else. Step-by-step guide with a smoke test: **docs/ml_venues.md**.

| Venue | Listing | PDF | Notes |
|---|---|---|---|
| NeurIPS | dblp | proceedings.neurips.cc, address computed from the paper page | Datasets & Benchmarks track excluded |
| ICML, UAI, CHIL, ML4H | dblp | PMLR, link read from the paper page (GitHub for newer volumes) | |
| ICLR | dblp | 2026: proceedings.iclr.cc, address computed; 2020–2025: arXiv copy | OpenReview asks programs for a browser check |
| AAAI | dblp | ojs.aaai.org, link read from the paper page | under 5 pages (student abstracts, demos) excluded |
| KDD, ICDM, IJCAI | dblp | author copies only (Unpaywall, then arXiv title search) | publisher sites blocked until permission |

Every ML venue ends its `fulltext` chain with `arxiv` (fulltext/arxiv.py): when the official PDF can't be had,
the arXiv API is searched for the exact title, a hit is accepted only if the first author matches too, and
its PDF is used (`via: arxiv`), at arXiv's rate of one request every 3 seconds.

How a paper is processed:
1. **dblp** lists every paper of each proceedings volume (table of contents key such as
   `db/conf/icml/icml{year}.bht`). dblp metadata is CC0; it has no abstracts. The lists are read from dblp's
   monthly XML snapshot (`dblp_dump`, https://doi.org/10.4230/dblp.xml), because dblp.org now puts automated
   requests behind a browser check; without `dblp_dump` the live search API is used.
2. **Rules on the dblp record:** title rules (surveys, reviews, position papers, tutorials), `exclude_url_pattern`
   on the paper page address (non-research tracks), `min_pages`.
3. **Recent first:** `year_weights` orders each venue's queue so about 75% of the papers come from 2024–2026.
4. **PDF:** `pdf_url_rewrites` turn the paper page address into the PDF address (plain or `re:` regular
   expression rules); otherwise Unpaywall and the page's `citation_pdf_url`. arXiv links go to export.arxiv.org.
5. **Main text only:** the PDF is cut to `max_pdf_pages` before GROBID, and `main_text_only` drops sections from
   the first appendix on ("Appendix", "Supplementary", "Paper Checklist", or letter-numbered sections).
6. **Parallel and polite:** `fetch_workers` papers are in flight at once, but each website still gets one request
   at a time at its rate limit. `require_grobid: true` stops `fetch` if GROBID is down. `keep_pdfs: false`
   keeps GROBID's TEI instead of the PDFs (about 15 GB saved).

---

## Adding venues

There are four levels, from no code to one small class. See **docs/adding_a_source.md** for worked examples.

1. **Another journal that Europe PMC and PubMed Central cover: YAML only.** Copy a journal block and change the
   key, name and `query` (an ISSN query such as `ISSN:"1234-5678"` also works). Run `enumerate` and `status`.
2. **A site that serves PDFs at a predictable address: YAML only.** Use `fulltext: [open_pdf]` with a
   `pdf_url_patterns` entry.
3. **A computer science conference that dblp covers: YAML only.** Use `listing: {source: dblp, toc: [...]}` and
   `fulltext: [open_pdf]`, with `pdf_url_rewrites` if the PDF address follows from the paper page address
   (see config_ml.yaml).
4. **A new kind of source** (OpenReview, ACL Anthology, arXiv, a publisher API): write a listing source
   (`sources/_template.py`) and, if needed, a fetcher (`fulltext/_template.py`), register each in one line, and add
   an offline test. The pipeline, rules, state, export and provenance need no changes.
   `tests/test_plugins.py` runs a fake ML conference through the whole pipeline this way.

---

## Better PDF text with GROBID

Text from JATS XML (journals) is clean and keeps its section headings. Text from PDFs (MEDINFO/MIE) is extracted
with PyMuPDF by default, which gives one block of text without headings and can include running page headers.
**GROBID**, a free machine-learning tool for scientific PDFs, recovers the sections.

```bash
docker run --rm --init --ulimit core=0 -p 8070:8070 grobid/grobid:0.9.1-crf    # terminal 1: leave running
python -m paper_corpus grobid-trial --n 12      # terminal 2: compare on 12 cached PDFs, changes nothing
python -m paper_corpus reparse                  # re-extract every PDF paper with GROBID (parallel, resumable)
python -m paper_corpus export
```
When GROBID is running, `books` and `fetch` use it automatically. Full setup for Windows/WSL, and how to read the
trial report: **docs/grobid_setup.md**.

---

## Output

```
dataset/
  README.md                    counts per venue and year, parsers used (generated)
  papers.jsonl                 one JSON record per paper  <- main file
  metadata.csv                 metadata only (opens in Excel / Sheets)
  text/<venue>/<paper_id>.md   readable full text
  provenance/candidates.csv    EVERY candidate considered, with eligibility, status and reason
  provenance/audit_sample.csv  a stratified sample for a hand check of the filters and text
  pdf_fallback/                PDFs whose text could not be extracted (usually empty)
```
`paper_id` is the DOI made filename-safe (`10.1038/s41746-024-01009-8` becomes `10_1038_s41746_024_01009_8`).

Main fields of `papers.jsonl`:

| Field | Description |
|---|---|
| `paper_id`, `doi`, `pmid`, `pmcid` | Identifiers |
| `venue`, `venue_name`, `year` | Venue key and name; conference year (proceedings) or publication year (journals) |
| `title`, `authors`, `journal`, `volume`, `issue`, `pages` | Bibliographic details |
| `article_type`, `subjects`, `pub_types`, `keywords`, `mesh` | Classification from the publisher and PubMed |
| `license`, `is_open_access`, `cited_by_count` | As reported by the source (citation count is a snapshot) |
| `abstract` | Abstract text |
| `sections` | `[{heading, level, text}]` in reading order |
| `full_text` | Abstract plus all sections as one Markdown string (`## Heading` lines) |
| `references` | Reference list as plain strings |
| `n_words` | Body words (abstract excluded) |
| `parser` | `jats`, `elsevier`, `grobid`, `pymupdf` or `pdf_only` |
| `abstract_extracted` | The abstract as read from the file. For PDF papers, `abstract` is the official one from the listing |
| `retrieved_via`, `source_url`, `retrieved_at` | Provenance: e.g. `ncbi_efetch`, `book:SHTI316.pdf`, `direct` |

`work/` (state database, raw cache, parsed JSON, logs) stays on the machine that ran the scraper. It allows
re-parsing without downloading again, and holds one log file per command run.

---

## Validating the corpus (junk rate)

Every scraped corpus contains some junk. How much is measured in two stages:

1. **Automatic checks on every paper:**
   ```bash
   python -m paper_corpus validate
   ```
   - **Severe flags** (probably junk): empty text, duplicate DOI or title, near-duplicate text (MinHash), garbled
     characters, not English, and text that doesn't match the paper's official abstract and title (a wrong book
     cut or a wrong PDF).
   - **Quality flags** (usable but dirty): leftover page headers, table cells, references in the body, very long
     texts, missing abstract or references.
   - **Eligibility hints:** titles or abstracts suggesting a review, protocol, perspective and similar.

   The output (`work/validation/<time>/`) holds `summary.md` (flag rates per venue and parser, duplicate groups)
   and `flags.csv` (one row per paper, with every metric).
2. **A hand check of a sample.** `audit_sample.csv` lists 120 papers from three groups: severe-flagged 30,
   other-flagged 30 and clean 60. The papers are spread across venues, and flagged papers are deliberately
   over-sampled. For each paper, mark `junk (y/n)` and a reason. Then:
   ```bash
   python -m paper_corpus validate --score work/validation/<time>/audit_sample.csv
   ```
   This gives **x**, the share of junk in the whole corpus, with a 95% confidence interval. It weights each
   group by its share of the corpus. It also reports how often each flag really meant junk, which shows which
   checks can later remove junk automatically.

Run it again after `reparse` (GROBID) or a new venue to see what changed. The group sizes can be changed with
`--audit S,F,C`.

---

## Commands

| Command | Purpose |
|---|---|
| `enumerate` | List candidates and apply metadata rules. Safe to rerun: it refreshes metadata and never undoes download work |
| `books [--download] [--replace-direct]` | Cut whole-volume PDFs into papers (not limited by `target_total`); `--replace-direct` also replaces repository copies with the published version |
| `fetch [--target N] [--retry-failed]` | Download and parse until N papers are accepted |
| `reparse [--workers N]` | Re-extract PDF papers with GROBID |
| `reparse --xml` | Re-parse journal papers from the cached XML (offline; after a parser fix) |
| `grobid-trial [--n N] [--venue V]` | Compare GROBID and PyMuPDF on a sample; writes a report, changes nothing |
| `export` | Write `dataset/` |
| `validate [--audit S,F,C]` / `validate --score FILE` | Junk checks and hand-check sample / junk-rate estimate with 95% CI |
| `status` | Counts per venue and year, and the most common exclusion and failure reasons |
| `run` | `enumerate` + `books` + `fetch` + `export` |

All commands accept `--config path/to/config.yaml`. Each run writes a log to `work/logs/`.

---

## Legal and ethical notes

- **Only open access full text, via routes that allow automated access:** official APIs (Europe PMC, NCBI
  E-utilities, Unpaywall, Elsevier with a personal key) and open access PDFs. Paywalled papers are never collected.
- **PubMed Central's and Europe PMC's websites are never scraped.** Their terms forbid bulk downloads outside the
  APIs. They are listed in `pdf.blocked_hosts`.
- **Requests are polite:** per-host rate limits, a contact email in every request, and back-off on 429/5xx.
- **Bot-protected pages are skipped unless the paid Bright Data fallback is explicitly configured.** It was not used
  for the November 2026 corpus.
- **Papers keep their licenses**, mostly CC BY, CC BY-NC (IOS Press) and CC BY-NC-ND (Lancet). Use the corpus for
  non-commercial research, keep it within the lab, and don't redistribute it publicly.

---

## Tests

```bash
pip install pytest && python -m pytest
```
67 offline tests, with no network: every outside service is replaced by a fake. They cover:
- parsers (JATS, Elsevier, PyMuPDF, GROBID)
- eligibility rules and their order
- config checking and the upgrade of v0.5 configs
- fetcher behaviour: blocked hosts, source skipping, Elsevier refusal, Bright Data
- full runs: balancing across venues, venue dropping, resuming, fallbacks
- whole-volume splitting and repair
- GROBID `reparse` and the trial report
- the junk validator: every check, near-duplicates, the sample and the stratified estimate
- a brand-new source and fetcher plugged in end to end

Version 1.0 was also checked against the previous scraper (`mi_corpus` v0.5.3) on identical inputs. Every
database row, parsed paper and export file came out the same. A `work/` folder from v0.5.3 can be used with v1.0
directly.

---

## Known limitations

- **AMIA is excluded:** free to read but not open access, so there is no permitted automated route.
- **JAMIA is the open access subset only** (about a third of its research papers).
- **The Lancet Digital Health has only its PubMed Central papers** (109) unless an Elsevier key with access is
  available. A key used from a home network was refused (403).
- **Until GROBID is run, MEDINFO/MIE text has no section headings** and may contain page headers.
- **The eligibility filters have not been audited yet**; `provenance/audit_sample.csv` is set up for that. A few
  reviews or opinion pieces may remain.
- **Europe PMC indexing is uneven:** 2026 is partial, and JMIR Medical Informatics 2023 looks low in the index.
- **Two listing sources are implemented:** Europe PMC and dblp. Others (OpenReview directly, ACL Anthology) need a
  plugin.
- **ML corpus: KDD, ICDM and IJCAI have author copies only** until ACM, IEEE and IJCAI give permission, so they are
  smaller and biased towards papers whose authors posted them on arXiv.
- **ML corpus: dblp table of contents keys are guessed by pattern.** A venue or year with 0 rows after `enumerate`
  needs its key added by hand (docs/ml_venues.md, step 5c).
- **ML corpus: the dblp snapshot is monthly,** so the newest proceedings appear up to a month late.
- **ML corpus: the appendix cut relies on GROBID's headings.** An appendix without an "Appendix" heading or a
  letter number stays in; `max_pdf_pages` limits how much.

---

## Data availability

The corpora themselves are **not** in this repository, on purpose:
- **Licenses.** Most papers are free to read but not licensed for redistribution. The papers that are openly
  licensed carry different licenses (CC BY, CC BY-NC, CC BY-NC-ND), and arXiv papers carry the license each author
  chose. A public copy of the full texts would redistribute many of them without permission.
- **Size and permanence.** 30,000 texts take well over a gigabyte, and anything committed to git stays in its
  history even after it is deleted.

What can be shared, and how to rebuild the rest:
- **The code and configs** (this repository) rebuild the same corpus: the same seed selects the same papers.
- **Selection records:** `dataset/provenance/candidates.csv` lists every candidate paper with its identifiers
  (DOI, PMCID, dblp key), year, and the reason it was kept, excluded or failed. These are bibliographic facts,
  not paper text; dblp's metadata is CC0.
- **The dblp snapshot** used for the ML corpus has a DOI (https://doi.org/10.4230/dblp.xml); cite its date.
- **Validation results** (`summary.md`, scores) describe corpus quality without containing paper text.

If a text release is needed, the safe subset is the openly licensed papers (for example CC BY), with each paper's
license recorded, published on a data host such as Zenodo or Hugging Face rather than in git.

---

## Version history

Every version is a tagged commit, with what changed and why in its commit message and in **CHANGELOG.md**:
`v0.5.3` (the original medical informatics scraper, `mi_corpus`), `v1.0.0` (the general, venue-agnostic
rewrite), `v1.1.0`–`v1.3.0` (validation, parser fixes, GROBID cleaning) and `v2.0.0`–`v2.0.5` (the ML venues).
Versions before v0.5.3 were not kept; CHANGELOG.md describes them.

---

## License and citation

The code is released under the MIT License (see LICENSE). This covers the code only, not any paper collected
with it. If you use it, please cite it as described in CITATION.cff.
