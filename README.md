# mi_corpus: medical informatics paper corpus (v0.5.3)

## Changes in v0.5.3
- `books`: each volume PDF first identifies its own volume (from the DOIs printed where the page offset predicts) and only cuts papers of that volume. Earlier matches from the same file that belong to other volumes are undone (status `failed`, reason `book_mismatch_reset`) so the right book can supply them. The title fallback ignores common words.

## Changes in v0.5.2
- A search that returns all its pages but up to 3% fewer records than Europe PMC announced counts as complete (its totals run slightly high).

## Changes in v0.5.1
- Europe PMC search: pages of 500 records with up to 3 minutes each and 3 retries per page. An incomplete search now stops with a clear error, and `enumerate` names the venues to rerun. A partial result is never saved as complete (this is what dropped npj 2020–2023).

## Changes in v0.5 (scale-up to 10,000)
- **Scope:** years 2020–2026, target 10,000. New fully open access venues: JAMIA Open, JMIR Medical Informatics, BMC Medical Informatics and Decision Making. MEDINFO/MIE 2-page short papers are now included (min 300 words for those venues).
- **Whole-book route for MEDINFO/MIE (`books`).** Each proceedings volume is one open access PDF. `books --download` tries to fetch them; any it can't get, you download in your browser into `books/` as `SHTI<volume>.pdf`. `books` then cuts every volume into papers using the page ranges from the metadata, checking each paper's DOI or title on its first page.
- **`reparse`:** once GROBID runs, re-extracts every PDF-based paper with section headings and without tables.
- **`local.yaml`:** your email and other personal settings live here. Updates never replace this file.
- **Blocked hosts:** the PMC and Europe PMC websites are never used for PDF downloads.
- **Export adds `provenance/`:** `candidates.csv` lists every paper considered and why it was kept, excluded or failed; `audit_sample.csv` lists 30 papers across venues for a hand check.
- **Subject rule:** JMIR "Research Letter" counts as research; BMC "Debate" is excluded.

### Run guide (v0.5.3)
```bash
echo 'contact_email: "you@post.bgu.ac.il"' > local.yaml    # once; survives all future updates
python -m mi_corpus enumerate          # metadata for 2020–2026, all venues (a few minutes)
python -m mi_corpus status             # check: every venue/year present (mie 2021 = volume 281)
python -m mi_corpus books --download   # fetch the MEDINFO/MIE volume PDFs it can; lists the rest
# download any listed volumes by hand into ./books as SHTI<volume>.pdf, then:
python -m mi_corpus books              # cut the volumes into papers
python -m mi_corpus fetch              # everything else, up to target_total
python -m mi_corpus export
```
The volumes are 270, 281, 294, 302, 316, 327 and 336 (MIE 2020–2026) and 290, 310 and 329 (MEDINFO 2021, 2023 and 2025). In File Explorer the books folder is `\\wsl$\Ubuntu-24.04\home\<you>\mi_corpus\books`.

**Optional, better PDF text:** install Docker Desktop with WSL integration, then run `docker run --rm --init -p 8070:8070 lfoppiano/grobid:0.8.2`. Check the GROBID docs for the current tag. With GROBID running before `books`, papers get section headings directly. If you start it later, run `python -m mi_corpus reparse` and then `export`.

## Changes in v0.4
- Only open access PMC papers are queued (JAMIA's non-open-access papers always failed, slowly).
- Full-text XML comes from NCBI E-utilities first (fast), with Europe PMC as the backup; server errors are retried once, not four times.
- After the first Elsevier refusal, Elsevier is skipped for the rest of the run.

## Changes in v0.3
- A PDF source (repository, publisher, landing page) that answers 5 times in a row without a PDF is skipped for the rest of the run, so MEDINFO/MIE papers without an open copy fail in about a second.

## Changes in v0.2 (after the first smoke test)
- **AMIA disabled.** Its PMC full text is free to read but not open access, so Europe PMC does not serve it, and PMC forbids bulk download from its website. Re-enable it in `config.yaml` only with a text-mining permission.
- **Lancet Digital Health: Elsevier API fallback** for papers not yet in PMC. This needs a free `ELSEVIER_API_KEY` (see below).
- **Faster failures.** Timeouts are 10 s to connect and 30 s to read. After 3 consecutive blocks from a host, the scraper stops calling it directly and uses Bright Data, or skips the host if no keys are set.
- **PDF lookup order:** Unpaywall, then known URL patterns, then the publisher landing page. A paper usually needs at most one Bright Data call.
- **Narrower title rule.** "Retrospective review of…" and chart reviews are no longer treated as review articles.
- **`status` shows metadata exclusions:** it now lists why papers were excluded before download.

This tool builds a text-only corpus of **original research** papers (2024 to 2026) from six venues: MEDINFO, MIE, AMIA Annual Symposium, JAMIA, The Lancet Digital Health and npj Digital Medicine. It saves the full text of each paper without figures or tables, plus its metadata. There are no derived features.

## How it gets the papers

| Venue | Source | Text extraction |
|---|---|---|
| AMIA, JAMIA, Lancet Digital Health, npj Digital Medicine | Europe PMC full-text XML (JATS) via PMC ID | Direct from the structured XML: section headings kept; figures, tables, display formulas, acknowledgements dropped |
| MEDINFO (2025, vol 329), MIE (2024 vol 316, 2025 vol 327, 2026 vol 336) | Open access PDF via the DOI (Unpaywall, then the publisher page) | GROBID if running, otherwise PyMuPDF. The PDF is kept only when text extraction fails |

- **Paper lists and metadata:** every venue is listed with the Europe PMC search API.
- **JAMIA:** only papers whose full text is in PMC (open access or deposited manuscripts). Paywalled papers are never scraped.
- **Bright Data:** only a fallback. A request goes through the Web Unlocker only when a public page (in practice the IOS Press or Sage pages for MEDINFO/MIE) answers a normal request with bot protection.

**Eligibility rules:**
- **Year:** 2024 to 2026. For proceedings this is the conference year.
- **Publication type:** reviews, systematic reviews, meta-analyses, editorials, comments, letters, perspectives, viewpoints, policy pieces and corrections are excluded. The rules check Europe PMC publication types, JATS `article-type`, the article's heading subject and the title.
- **Length:** MEDINFO/MIE items under 4 pages (posters, short communications) and any paper with under 800 body words are excluded.

**Sampling:** the target is split evenly across venues. Within a venue the order is a seeded shuffle, taken round-robin across years. If a venue runs out or fails, its share goes to the other venues. If a venue fails 25 times with zero successes, it is dropped for that run. Raising `target_total` later continues the same order, so a 2,000-paper corpus contains the first 1,000.

## Setup (WSL, Ubuntu-24.04 distro)

```bash
unzip mi_corpus.zip && cd mi_corpus
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
nano config.yaml          # set contact_email (your BGU address)
```

Optional, for better PDF text from MEDINFO/MIE: run GROBID in Docker. Check the GROBID docs for the current image tag.

```bash
docker run --rm --init -p 8070:8070 lfoppiano/grobid:0.8.2
```

## Run

```bash
python -m mi_corpus enumerate          # metadata only, a few minutes; prints eligible counts per venue
python -m mi_corpus status             # check every venue found papers in every year
python -m mi_corpus fetch --target 12  # smoke test: about 2 papers per venue
python -m mi_corpus fetch              # full run to target_total (1000); safe to stop and rerun
python -m mi_corpus export             # writes ./dataset
```

**Useful options:**
- `fetch --retry-failed` re-queues papers that failed (for example, after you add Bright Data keys).
- `python -m mi_corpus run` does all three steps.

**Logs:** every run writes a chronological log to `work/logs/`. The console shows progress bars.

**If a venue shows 0 records after `enumerate`:** change its `query` in `config.yaml` to an ISSN query:
- `ISSN:"2589-7500"` (Lancet Digital Health)
- `ISSN:"2398-6352"` (npj Digital Medicine)
- `ISSN:"1527-974X"` (JAMIA)
- `ISSN:"1942-597X"` (AMIA)

Then run `enumerate` again. AMIA 2025 proceedings appear in PMC only months after the symposium, so AMIA may have only 2024 for now.

## Output (`dataset/`, the folder to share)

```
dataset/
  README.md            counts per venue × year, parsers used
  papers.jsonl         one record per paper: metadata + abstract + sections + full_text + references
  metadata.csv         metadata only (opens in Sheets/Excel)
  text/<venue>/<paper_id>.md   readable full text, one file per paper
  pdf_fallback/        only papers whose text could not be extracted
```

`paper_id` is the DOI made filename-safe (e.g. `10_1038_s41746_025_01234_5`).

**Metadata fields:**
- **Identifiers:** DOI, PMID, PMCID
- **Venue and date:** venue, year, journal, volume, issue, pages, first publication date
- **Paper details:** title, authors, article type, subjects, publication types, keywords, MeSH terms
- **Access:** license, open access flag
- **Other:** citation count (Europe PMC)
- **Provenance:** source URL, retrieval method, parser, word count

`work/` (state database, raw cache, logs) stays on your machine. It lets you re-parse without downloading again.

**Size:** about 1,000 papers is roughly 100 to 150 MB, which is small enough to upload the `dataset/` folder to the lab's shared Google Drive by hand. Name each upload with a version, e.g. `mi_corpus_v0.1_2026-11`.

**Licenses:** CC BY, CC BY-NC (IOS Press) and CC BY-NC-ND (Lancet) all allow lab research use. Keep the Drive folder lab-only. Do not publish the corpus.

## Bright Data setup (about 5 minutes)

Menu names may differ slightly in the current control panel.

1. Log in at brightdata.com and open the control panel.
2. **Create a Web Unlocker zone:** Proxies & Scraping → Add → **Web Unlocker API**. Name it `mi_corpus_unlocker` and create it. Leave "Premium domains" off unless the log shows failures on a premium site.
3. **Create an API key:** Account settings → API keys → Add key. Copy it once; it is shown only at creation.
4. **Make both available in WSL:**
   ```bash
   echo 'export BRIGHTDATA_API_KEY="paste-key-here"' >> ~/.bashrc
   echo 'export BRIGHTDATA_ZONE="mi_corpus_unlocker"' >> ~/.bashrc
   source ~/.bashrc
   ```
5. **Test it:**
   ```bash
   curl -s https://api.brightdata.com/request -H "Authorization: Bearer $BRIGHTDATA_API_KEY" \
     -H "Content-Type: application/json" \
     -d "{\"zone\":\"$BRIGHTDATA_ZONE\",\"url\":\"https://geo.brdtest.com/welcome.txt\",\"format\":\"raw\"}"
   ```
6. `fetch` then logs "Bright Data fallback enabled" and reports how many unlocker requests each run used. `brightdata.max_requests_per_run` in `config.yaml` caps the spend.

## Elsevier API key (for Lancet Digital Health, about 3 minutes)

1. Go to dev.elsevier.com and click "I want an API Key". Register or sign in with a free Elsevier ID; your BGU email is fine.
2. Create a key. For the label use e.g. `mi_corpus`, and for the website field `https://bgu.ac.il`. Accept the terms.
3. Add the key in WSL:
   ```bash
   echo 'export ELSEVIER_API_KEY="paste-key-here"' >> ~/.bashrc && source ~/.bashrc
   ```
4. **Test it:** this should print an XML start tag, not an error.
   ```bash
   curl -s -H "X-ELS-APIKey: $ELSEVIER_API_KEY" \
     "https://api.elsevier.com/content/article/doi/10.1016/S2589-7500(21)00078-9?httpAccept=text/xml" | head -c 300
   ```

Outside the BGU network, the key gives full text only for open access articles. That covers all of The Lancet Digital Health.

## Tests

`pip install pytest && python -m pytest tests` runs offline tests: parsing, filters, sampling, and an end-to-end run with faked network calls.
