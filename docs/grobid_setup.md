# GROBID: setup, trial and re-extraction

This guide assumes no prior Docker experience. It is written for Windows with WSL (Ubuntu), which is where the
scraper runs. On Linux or macOS, skip the Docker Desktop part and install Docker the usual way.

## Why GROBID

A PDF stores characters at positions on a page. It doesn't know what a heading, a paragraph or a page header
is. The default extractor (PyMuPDF) therefore gives each MEDINFO/MIE paper as **one block of text with no
section headings**. Running page headers, page numbers and table cells can also slip into it. In the November 2026
corpus that is 3,659 papers (MEDINFO and MIE).

GROBID is a free, open source tool built specifically for scientific PDFs. It uses machine-learning models to
recognise the title, abstract, section headings, paragraphs, figures, formulas and references, and it drops page
headers and footers. For later steps that need sections (Introduction, Methods, Results...), this matters a lot.

GROBID runs as a small **server** on your own computer: the scraper sends it a PDF and gets structured XML back
(the format is called TEI). Nothing leaves your machine.

## Words you'll meet

- **Docker:** a tool that runs a ready-made software package (an **image**) in an isolated box (a **container**),
  so you don't have to install Java, models and libraries yourself.
- **Image tag:** the version label after the colon, e.g. `grobid/grobid:0.9.1-crf`.
- **Port:** a numbered door on your computer. GROBID listens on port 8070, so it is reachable at
  `http://localhost:8070` ("localhost" means your own computer).

## 1. Install Docker Desktop (once, about 10 minutes)

1. Download Docker Desktop for Windows from docker.com and run the installer. Keep the option
   **"Use WSL 2 instead of Hyper-V"** checked.
2. Restart Windows if asked, then open Docker Desktop and wait until it says it is running.
3. In Docker Desktop: **Settings → Resources → WSL integration**. Turn on the switch for **Ubuntu-24.04**.
   Click **Apply & restart**.
4. Open your Ubuntu (WSL) terminal and check that Docker answers:
   ```bash
   docker --version
   ```
   You should see a line like `Docker version 2x.x.x`. If you get "command not found", step 3 didn't take: reopen
   the terminal, or redo step 3.

**Memory:** GROBID needs about 4 GB of RAM for full papers. WSL gets half of your computer's RAM by default, so a
machine with 16 GB is fine. With 8 GB, close other heavy programs while GROBID runs.

## 2. Start GROBID

There are two images. Start with the light one:

| Image | Size | Notes |
|---|---|---|
| `grobid/grobid:0.9.1-crf` | about 500 MB | Fast, low memory, runs well on a normal laptop CPU. **Start here.** |
| `grobid/grobid:0.9.1-full` | about 8 GB | Adds deep-learning models; somewhat more accurate on some parts, much slower without a GPU. Docker on Windows can't use the GPU. |

0.9.1 was the latest release when this guide was written (December 2026). Check the GROBID documentation for a
newer tag. The first start downloads the image, which takes a few minutes; later starts take seconds.

In the WSL terminal:
```bash
docker run --rm --init --ulimit core=0 -p 8070:8070 grobid/grobid:0.9.1-crf
```
What the parts mean:
- `--rm`: delete the container when you stop it (the downloaded image stays).
- `--init` and `--ulimit core=0`: recommended by GROBID; they keep a crashed PDF from leaving huge files behind.
- `-p 8070:8070`: connect port 8070 on your computer to port 8070 inside the container.

**This terminal is now busy running GROBID: leave it open.** Open a **second** WSL terminal for everything else.
To stop GROBID later, press `Ctrl+C` in the first terminal.

Check that it answers (in the second terminal):
```bash
curl -s http://localhost:8070/api/isalive
```
It should print `true`. If it prints nothing, wait 30 seconds (it loads its models) and try again.

## 3. Run the trial (changes nothing)

In the second terminal:
```bash
cd ~/paper_corpus && source .venv/bin/activate
```
```bash
python -m paper_corpus grobid-trial --n 12
```
This takes 12 papers whose PDFs are already in `work/cache/pdf/`, spread across MEDINFO and MIE and across short
(2-page) and full papers. It extracts each with both PyMuPDF and GROBID and writes a report. The database is not
touched.

To look at one venue only, or at more papers:
```bash
python -m paper_corpus grobid-trial --n 20 --venue mie
```

The output folder is printed at the end, e.g. `work/grobid_trial/20261202_141500/`. In Windows File Explorer it is
under `\\wsl$\Ubuntu-24.04\home\<you>\paper_corpus\work\grobid_trial\`. It holds:
- `report.md`: the summary and one block per paper. Open it in VS Code (Ctrl+Shift+V shows it formatted).
- `comparison.csv`: every number per paper. It opens in Excel.
- `papers/`: for each paper the original PDF and both extracted texts (`.pymupdf.md` and `.grobid.md`), so you can
  read them side by side.

## 4. Reading the trial report

| Metric | What it means | What good looks like for GROBID |
|---|---|---|
| sections with a heading | Real section structure found | 4 or more for full papers (Introduction, Methods, Results, Discussion...); 2-pagers may have 2 to 4. PyMuPDF is always 0 |
| body words | Length of the text used for the min_words check | Close to PyMuPDF's, usually a bit lower, because headers and junk are gone |
| abstract words | Did it find the abstract? | Above 0 for nearly every paper |
| boilerplate lines | Repeated short lines and bare page numbers (page furniture) | Near 0. PyMuPDF often has several |
| kept_of_pymupdf | Share of PyMuPDF's words also present in GROBID's text | About 0.85 to 1.0. Clearly lower means GROBID dropped content, or PyMuPDF had a lot of junk: check the paper's two `.md` files |
| title match | GROBID's title compared with the official title | Near 1.0. Low values mean GROBID misread the first page |
| status_if_grobid | What the rules would decide with GROBID's text | Same as now. A change to "rejected (too_short...)" means GROBID found less text than the 300-word minimum |

**Then open 3 or 4 papers' files side by side** (the `.pdf`, `.pymupdf.md` and `.grobid.md`) and check by eye:
- Are the headings real headings, not sentences?
- Is any paragraph missing?
- Are there any page headers left?

The numbers tell you where to look. Reading the papers tells you whether it's right.

## 5. Re-extract every PDF paper with GROBID

When the trial looks good, first make a backup of the current state and texts (the `parsed` folder is a few
hundred MB), so you can always go back or compare:
```bash
cp work/state.sqlite work/state_before_grobid.sqlite && cp -r work/parsed work/parsed_before_grobid
```
Then, with GROBID still running:
```bash
python -m paper_corpus reparse
```
This re-reads every PDF-based paper from the cache (no downloads) and replaces its text with GROBID's version.
Papers already parsed with GROBID are re-read from their cached GROBID output, so reader fixes reach them
without calling GROBID again.
It sends 4 PDFs to GROBID at a time (`grobid.workers` in config.yaml). On a laptop CPU, expect very roughly 1 to 3
seconds per short paper, so 1 to 3 hours for 3,659 papers. That's an estimate: the trial report shows the real time
per paper on your machine. It is safe to stop with `Ctrl+C` and run again; papers already done are re-read
from their cached GROBID output in seconds, not sent to GROBID again.

At the end, the log line `Reparse results:` counts what changed, e.g. `accepted->accepted (grobid): 3600`. Then
rebuild the dataset:
```bash
python -m paper_corpus export
```

**If GROBID crashes or stops answering mid-run:** restart it (step 2) and run `reparse` again.

**From now on**, every new PDF paper (from `books` or `fetch`) is parsed with GROBID automatically whenever GROBID
is running, and with PyMuPDF when it isn't. The `parser` field of each paper records which one was used.

## Troubleshooting

| Problem | Fix |
|---|---|
| `docker: command not found` in WSL | Docker Desktop isn't running, or WSL integration is off (step 1.3) |
| `port is already allocated` | GROBID is already running in another terminal, or something else uses port 8070. Use `-p 8071:8070` and set `grobid: {url: http://localhost:8071}` in local.yaml |
| `isalive` prints nothing for a long time | Watch the first terminal for errors. Make sure Docker Desktop has enough memory (Settings → Resources) |
| Container exits with code 134 | The full image needs CPU features your machine lacks; use the `-crf` image |
| Trial says "No cached PDFs found" | Run the commands from the scraper folder that contains `work/` |
