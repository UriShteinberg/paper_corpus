# The ML venues corpus (config_ml.yaml): step by step

This guide builds the second corpus: about 30,000 research papers from general machine learning and AI venues.
It assumes no scraping knowledge. Every command is one block; run them one at a time, in order.

**What you get:** main-track research papers from NeurIPS, ICML, ICLR, AAAI, KDD, ICDM, IJCAI, UAI, CHIL and
ML4H, 2020 to 2026, about three quarters of them from 2024–2026. Each paper is the main text only, split into
sections by GROBID. Appendices, checklists, surveys, position papers, tutorials and dataset tracks are left out.

**It is a separate corpus.** It has its own config file (`config_ml.yaml`) and its own folders (`work_ml/`,
`dataset_ml/`). The medical corpus (`config.yaml`, your `local.yaml` paths) is never touched.

---

## 1. How it finds and reads papers (the idea in plain words)

1. **The list of papers comes from dblp** (dblp.org), the big free index of computer science papers. For each
   venue and year, dblp has a "table of contents" with every paper: title, authors, pages, and a link to the
   paper's official page. dblp's data is free to reuse (CC0). dblp has no abstracts; GROBID reads them from
   the PDF. Since late 2026 dblp.org asks for a browser check before answering programs, so the scraper reads
   dblp's **official data file** instead: a monthly snapshot of all of dblp (one file, about 1 GB, with a DOI),
   which you download once in your browser (step 5a). It is faster, and it makes the corpus reproducible.
2. **The PDF comes from the venue's own website**, worked out from the official page link:

   | Venue | Official page | PDF |
   |---|---|---|
   | NeurIPS | proceedings.neurips.cc/…/hash/…-Abstract-Conference.html | same address with `file` and `-Paper-Conference.pdf` |
   | ICML, UAI, CHIL, ML4H | proceedings.mlr.press/v235/abbas24a.html | read from the page (newer volumes keep PDFs on GitHub) |
   | ICLR 2026 | proceedings.iclr.cc/…/hash/…-Abstract-Conference.html | same address with `file` and `-Paper-Conference.pdf` |
   | ICLR 2020–2025 | openreview.net/forum?id=… | **arXiv copy**: OpenReview asks every program for a browser check, so it is not contacted |
   | AAAI | ojs.aaai.org/…/article/view/… | read from the page (one extra request) |
   | KDD, ICDM, IJCAI | the publisher (ACM, IEEE, IJCAI) | **not used**: only free author copies (arXiv, university pages) found through Unpaywall, then an arXiv title search |

   **The arXiv step** (every venue, only when the official PDF can't be had): one search of arXiv's API for
   the exact title, accepted only if the first author also matches, then the arXiv PDF. arXiv asks for one
   request every 3 seconds (the config uses 4), so each such paper takes about 8 seconds; other venues keep downloading meanwhile.
   These papers are marked `via: arxiv`.

   So for most venues no page is opened at all: the PDF address is computed. That makes it fast and polite.
3. **Only the first pages are kept** (15 by default, 12 for AAAI). An ML paper has 8–9 pages of main text, then
   references, then often 20+ pages of appendix. Cutting first saves GROBID most of its work.
4. **GROBID splits the text into sections.** Sections from the first appendix on are dropped: a heading such as
   "Appendix", "Supplementary material" or "NeurIPS Paper Checklist", or a section numbered with a letter
   ("A", "B.2"). The record says how many were dropped (`appendix_sections_dropped`).
5. **Recent papers come first.** Every venue's queue is ordered so about 75% of the papers are from 2024–2026
   (`year_weights` in the config). Stop at any point and the corpus is still mostly recent.

**Why KDD, ICDM and IJCAI are smaller.** Their publishers (ACM, IEEE, IJCAI) don't allow automated downloads
from their sites without permission. Until permission arrives, only copies the authors put online themselves are
used (on arXiv, for example). That is maybe a third to a half of their papers. When permission arrives, delete
that publisher's line under `blocked_hosts` in `config_ml.yaml` and the two `pdf_use_landing_page: false` lines,
then rerun `enumerate` and `fetch`.

---

## 2. Before you start

You need:
- the code installed (section 3),
- GROBID running (docs/grobid_setup.md; for example `~/grobid-0.9.1`, `./gradlew run`),
- about 3 GB of free disk for 30,000 papers (the PDFs are not kept, only GROBID's output).

`fetch` refuses to start if GROBID is not running (`require_grobid: true`), so you can't build the corpus with
the weaker PyMuPDF text by mistake.

---

## 3. Install

Open an Ubuntu terminal (or any Linux or macOS terminal). Go to your home folder:
```bash
cd ~
```

Download the code:
```bash
git clone https://github.com/UriShteinberg/paper_corpus.git
```

Go into the folder. **Every command below must be run from here**, otherwise Python says "No module named
paper_corpus":
```bash
cd ~/paper_corpus
```

Make a Python environment for it (once):
```bash
python3 -m venv .venv
```

Turn it on (every time you open a new terminal):
```bash
source .venv/bin/activate
```

Install the libraries it needs (once):
```bash
pip install -r requirements.txt
```

Give your email address, sent to Unpaywall as polite identification (once):
```bash
echo 'contact_email: "you@university.edu"' > local.yaml
```

Check that everything works (should end with "passed"):
```bash
python -m pytest -q
```

For this corpus only `contact_email`, `grobid` and `brightdata` are taken from `local.yaml`; other overrides
for it go in `local_ml.yaml`.

---

## 4. Start GROBID (terminal 1)

Open a **second** Ubuntu terminal and leave it open the whole time:
```bash
cd ~/grobid-0.9.1
```
```bash
./gradlew run
```
Wait until it prints a line with "Started" (the progress shows about 88% and stays there: that is normal, it
means it is running). Check it from your first terminal:
```bash
curl http://localhost:8070/api/isalive
```
It should print `true`.

---

## 5. The smoke test (about 20 papers per venue)

Go back to terminal 1 (in `~/paper_corpus`, with `.venv` on).

**Step 5a: download the dblp data file (once).**
1. In your Windows browser, open `https://doi.org/10.4230/dblp.xml`. It leads to dblp's page on DROPS
   (Dagstuhl's publication server) listing the monthly snapshots.
2. Click the newest one ("Monthly Snapshot XML Release of …") and download its `.xml.gz` file, named like
   `dblp-2026-12-01.xml.gz` (about 1 GB). You do **not** need the `.dtd` file.
3. Back in Ubuntu, make a folder for it:
   ```bash
   mkdir -p ~/paper_corpus/dblp
   ```
4. Move the file there under the name the config expects (`dblp.xml.gz`):
   ```bash
   mv /mnt/c/Users/<you>/Downloads/dblp-*.xml.gz ~/paper_corpus/dblp/dblp.xml.gz
   ```
5. Check it is there and about 1 GB:
   ```bash
   ls -lh ~/paper_corpus/dblp/
   ```

**Step 5b: list the papers.** The first time, this reads the whole file (a few minutes, with a progress bar)
and keeps only our 10 venues; the result is cached in `work_ml/cache/`, so later runs take seconds.
```bash
python -m paper_corpus enumerate --config config_ml.yaml
```

**Step 5c: look at the counts.**
```bash
python -m paper_corpus status --config config_ml.yaml
```
Every venue should have thousands of rows (CHIL, ML4H and UAI: hundreds). **A venue or year with 0 rows** means
dblp names that year's table of contents differently. To fix it:
1. open `https://dblp.org/db/conf/<venue>/` in a browser (for example `https://dblp.org/db/conf/kdd/`),
2. find the year and click its "[contents]" link,
3. the address ends with something like `db/conf/kdd/kdd2025.html`; the key is the same with `.bht`:
   `db/conf/kdd/kdd2025.bht`,
4. add it to that venue's `toc:` list in `config_ml.yaml`, with `{year}` in place of the year if the pattern
   repeats, and rerun step 5b.

(If the browser check stops you, it clears by itself in a few seconds; you are a human with a browser.)

**Step 5d: fetch 200 papers.** With 10 venues the balance gives each about 20.
```bash
python -m paper_corpus fetch --config config_ml.yaml --target 200
```
This takes about 10–15 minutes. Ctrl+C stops it safely; rerunning continues.

**Step 5e: check.**
```bash
python -m paper_corpus status --config config_ml.yaml
```
```bash
python -m paper_corpus export --config config_ml.yaml
```
```bash
python -m paper_corpus validate --config config_ml.yaml
```

Then look at a few papers yourself. They are plain text files, one folder per venue:
```bash
ls ~/paper_corpus/dataset_ml/text/
```
```bash
ls ~/paper_corpus/dataset_ml/text/neurips | head
```
Open one in Windows: in File Explorer, go to `\\wsl$\Ubuntu-24.04\home\<you>\paper_corpus\dataset_ml\text\`.

**What to check:**
1. the output of both `status` commands: every venue and year should have accepted papers,
2. `work_ml/validation/<newest folder>/summary.md`: few severe flags,
3. the failure reasons: run
   ```bash
   sqlite3 work_ml/state.sqlite "SELECT venue, reason, COUNT(*) FROM candidates WHERE status IN ('failed','rejected') GROUP BY venue, reason ORDER BY 3 DESC LIMIT 40"
   ```
   (if it says "command not found": `sudo apt install sqlite3` first)
4. the papers you opened: section headings present, text ending before the appendix.

---

## 6. The full run

Only after the smoke test looks right. This is long (roughly 10–20 hours for 30,000 papers), so it is built to
be stopped and continued:
```bash
python -m paper_corpus fetch --config config_ml.yaml
```
- **To pause:** Ctrl+C. Finished papers are saved; the few in progress go back to the queue.
- **To continue:** run the same command again. GROBID must be running.
- **If the laptop sleeps:** downloads time out and those papers are marked failed. After the run, retry them:
  ```bash
  python -m paper_corpus fetch --config config_ml.yaml --retry-failed
  ```

When it finishes:
```bash
python -m paper_corpus export --config config_ml.yaml
```
```bash
python -m paper_corpus validate --config config_ml.yaml
```

---

## 7. Settings you might change (all in config_ml.yaml)

| Setting | Now | What it does |
|---|---|---|
| `target_total` | 30000 | papers to collect; raise it and rerun `fetch` to grow the corpus |
| `year_weights` | 2024–26: 3, 2022–23: 1, 2020–21: 0.5 | how strongly recent years come first |
| `fetch_workers` | 4 | papers in flight at once; each website is still asked one request at a time |
| `max_pdf_pages` | 15 (AAAI 12) | pages given to GROBID |
| `min_words` | 1500 | main text shorter than this is rejected |
| `title_deny` | surveys, reviews, position papers, tutorials | regular expression on the title |
| `exclude_url_pattern` | NeurIPS Datasets & Benchmarks, demos, student abstracts | regular expression on the official page address |
| `min_pages` | AAAI 5, KDD 6, ICDM 6, IJCAI 5 | drops short and demo papers (from dblp's page numbers) |

Personal overrides for this corpus go in a new file `local_ml.yaml` next to `config_ml.yaml` (same format), so
the shared config stays clean. For example, a faster smoke test with 2 workers:
```bash
echo 'fetch_workers: 2' > local_ml.yaml
```

---

## 8. Rules followed (why some routes are not used)

- dblp metadata is CC0. The paper lists come from dblp's published monthly data file (DOI 10.4230/dblp.xml),
  which dblp provides for bulk use; dblp.org's browser check is never bypassed.
- NeurIPS, PMLR (ICML, UAI, CHIL, ML4H) and AAAI are open access proceedings; ICLR papers on OpenReview are
  CC BY 4.0. Each site gets at most one request per second.
- arXiv copies are found with arXiv's API and fetched from `export.arxiv.org`, arXiv's address for automated
  access, one request every 3 seconds over one connection, as arXiv asks.
- OpenReview (ICLR 2020–2025) asks programs for a browser check, so it is not contacted at all.
- ACM (KDD), IEEE (ICDM) and IJCAI sites are blocked in the config until permission is given. A doi.org link
  that leads to them is not followed either.
- Only the main text is kept and the corpus is for research use inside the lab.
