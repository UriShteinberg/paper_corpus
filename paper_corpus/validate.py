"""`validate`: estimate the share of junk papers (x) in an exported corpus.

"Junk" means a paper that should not be in the corpus as it is. Two kinds:
  * the text is unusable: empty or nearly empty, the wrong paper, garbled characters, not English, a duplicate
  * the paper is not original research (a review, protocol, editorial... that got past the filters)
Smaller problems (a few page headers, some table cells, references in the body) are recorded as quality
issues but are not junk on their own.

The method has two stages:

STAGE 1, automatic checks on every paper (fast, no network). Each check sets a flag:

  severe flags (probably junk)
    empty_text          fewer than 50 body words
    duplicate_doi       same DOI as another paper
    duplicate_title     same normalised title as another paper
    near_duplicate      body text >= 80% similar to another paper (bottom-k MinHash on 5-word shingles)
    garbled             broken characters: U+FFFD, (cid:NN) codes, glued words, letter-by-letter spacing
    not_english         too few common English words (texts of 200+ words)
    text_mismatch       the text belongs to another paper (wrong book cut, wrong PDF). Any of:
                        - the body barely mentions the official abstract's AND title's words
                        - the abstract found in the PDF/XML differs from the official abstract
                        - a PDF-based text carries another paper's DOI stamp from the same series
                          (e.g. "doi:10.3233/SHTI240451" inside paper SHTI260708; XML texts are fetched by
                          the paper's own ID, and their bodies may cite DOIs of the same journal)
  quality flags (usable, but dirty)
    boilerplate         5+ repeated short lines or bare page numbers (running headers, footers)
    table_residue       10%+ of lines are mostly numbers (table cells in the text)
    refs_in_body        10+ lines that look like references inside the body
    too_long            more than 20,000 body words (merged papers or appendices)
    no_abstract, no_references, unstructured (no section headings)
  eligibility flags (maybe not original research)
    eligibility_hint    title or abstract words such as protocol, perspective, tutorial, "this review"

STAGE 2, a hand check of a sample (default 30 + 30 + 60 = 120 papers). Papers are split into three groups (strata): severe-flagged, other-flagged
and clean. A fixed number is drawn from each, spread across venues, in a seeded order. Flagged papers are
deliberately over-sampled, because that is where junk concentrates. You label each sampled paper in
audit_sample.csv (junk y/n and why). Then

    python -m paper_corpus validate --score <folder>/audit_sample.csv

computes x as a stratified estimate: x = sum over groups of (group share of the corpus) * (junk rate in the
group's sample), with a 95% confidence interval, plus how often each kind of flag really meant junk.

Outputs (work/validation/<time>/):
  summary.md        flag counts per venue and parser, duplicate groups, the automatic estimate, how to label
  flags.csv         one row per paper: every metric and flag
  audit_sample.csv  the papers to check by hand, with empty label columns
"""

import csv
import json
import logging
import math
import re
import zlib
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from tqdm import tqdm

from .core.records import meta_abstract

log = logging.getLogger(__name__)

SEVERE = ["empty_text", "duplicate_doi", "duplicate_title", "near_duplicate", "garbled", "not_english",
          "text_mismatch"]
QUALITY = ["boilerplate", "table_residue", "refs_in_body", "too_long", "no_abstract", "no_references",
           "unstructured"]
ELIGIBILITY = ["eligibility_hint"]
ALL_FLAGS = SEVERE + QUALITY + ELIGIBILITY

STOP = set("""a about above after again against all am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have having he her
here hers him his how i if in into is it its itself just me more most my no nor not now of off on once only or
other our ours out over own same she should so some such than that the their them then there these they this those
through to too under until up very was we were what when where which while who whom why will with you your""".split())
_WORD = re.compile(r"[a-z]+")
_TOKEN = re.compile(r"\S+")
_REF_LINE = re.compile(r"^\s*(\[\d+\]|\d{1,3}[.)])\s+\S.*\b(19|20)\d\d\b")
_REF_LINE2 = re.compile(r"\bet al\b.*\b(19|20)\d\d\b|\bdoi:\s*10\.|\bhttps?://doi\.org/", re.I)
_CID = re.compile(r"\(cid:\d+\)")
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\]\)>,;\"']+", re.I)
_SPACED = re.compile(r"(?:\b\w\s){6,}")     # "a b s t r a c t" letter-by-letter spacing
ELIGIBILITY_TITLE = re.compile(
    r"\b(protocol|perspective|viewpoint|commentary|editorial|tutorial|erratum|corrigendum|correction|"
    r"retraction|position paper|white paper|lessons learned|a review|an overview|overview of|survey of|"
    r"a survey|case report|guideline|recommendations? for)\b", re.I)
ELIGIBILITY_ABSTRACT = re.compile(
    r"\b(this (review|perspective|viewpoint|commentary|editorial|tutorial|protocol|position paper)|"
    r"we review\b|study protocol|this paper reviews|narrative review|we (present|describe) the protocol)", re.I)


# ----------------------------------------------------------------------------------------------- helpers

_ALNUM = re.compile(r"[a-z0-9]+")


def _norm_title(t):
    """Lowercase letters and digits only: 'Part 1: X' and 'Part 2: X' stay different."""
    return " ".join(_ALNUM.findall((t or "").lower()))


def _body(doc):
    return "\n\n".join(s.get("text") or "" for s in doc.get("sections") or [])


def _content_words(text):
    return {w for w in _WORD.findall((text or "").lower()) if len(w) > 3 and w not in STOP}


def sketch(text, k=64, n=5, max_words=4000):
    """Bottom-k MinHash sketch: the k smallest hashes of the text's 5-word shingles (a compact fingerprint)."""
    words = _WORD.findall((text or "").lower())[:max_words]
    hashes = {zlib.crc32(" ".join(words[i:i + n]).encode()) for i in range(max(0, len(words) - n + 1))}
    return sorted(hashes)[:k]


def jaccard_estimate(a, b, k=64):
    """Estimated Jaccard similarity of two texts from their bottom-k sketches."""
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    union_k = sorted(sa | sb)[:k]
    return sum(1 for h in union_k if h in sa and h in sb) / len(union_k)


def near_duplicate_pairs(sketches, threshold=0.8, min_shared=8, max_posting=50):
    """Pairs of paper IDs whose texts are >= threshold similar. Candidates come from an inverted index on
    sketch values (very common values are skipped), so not every pair has to be compared."""
    index = defaultdict(list)
    for pid, sk in sketches.items():
        for h in sk:
            index[h].append(pid)
    shared = Counter()
    for ids in index.values():
        if 1 < len(ids) <= max_posting:
            for i in range(len(ids)):
                for j in range(i + 1, len(ids)):
                    shared[(ids[i], ids[j])] += 1
    out = []
    for (a, b), c in shared.items():
        if c >= min_shared:
            j = jaccard_estimate(sketches[a], sketches[b])
            if j >= threshold:
                out.append((a, b, round(j, 2)))
    return out


def text_metrics(body):
    """Character- and line-level measurements used by the checks."""
    tokens = _TOKEN.findall(body)
    words = _WORD.findall(body.lower())
    lines = [ln.strip() for ln in re.split(r"\n+", body) if ln.strip()]
    short = Counter(ln for ln in lines if len(ln) <= 120)
    numeric_lines = sum(1 for ln in lines
                        if len(ln) < 200 and sum(c.isdigit() for c in ln) > 0.3 * max(1, sum(not c.isspace() for c in ln)))
    return {
        "n_tokens": len(tokens),
        "replacement_chars": body.count("�") + len(_CID.findall(body)),
        "long_token_share": sum(1 for t in tokens if len(t) > 25 and "http" not in t and "/" not in t) / max(1, len(tokens)),
        "one_char_share": sum(1 for t in tokens if len(t) == 1 and t.isalpha() and t.lower() not in ("a", "i")) / max(1, len(tokens)),
        "spaced_runs": len(_SPACED.findall(body)),
        "stopword_share": sum(1 for w in words if w in STOP) / max(1, len(words)),
        "boilerplate_lines": sum(c for c in short.values() if c >= 2) + sum(1 for ln in lines if re.fullmatch(r"\d{1,4}", ln)),
        "numeric_line_share": numeric_lines / max(1, len(lines)),
        "ref_like_lines": sum(1 for ln in lines if _REF_LINE.match(ln) or (len(ln) < 300 and _REF_LINE2.search(ln))),
    }


# ----------------------------------------------------------------------------------------------- stage 1

def check_paper(doc, listing_abstract=""):
    """Run every per-paper check. Returns (metrics, set_of_flags). Duplicate flags are added later."""
    body = _body(doc)
    m = text_metrics(body)
    n_words = doc.get("n_words") or len(body.split())
    m["n_words"] = n_words
    flags = set()
    if n_words < 50:
        flags.add("empty_text")
    # one-letter tokens: threshold high enough for math-heavy ML text (x, y, n, k ...)
    if (m["replacement_chars"] >= 5 or m["long_token_share"] > 0.02 or m["one_char_share"] > 0.15
            or m["spaced_runs"] >= 5):
        flags.add("garbled")
    if n_words >= 200 and m["stopword_share"] < 0.2:
        flags.add("not_english")
    # Does the body talk about what the official abstract and title talk about?
    body_words = _content_words(body)
    abs_words = _content_words(listing_abstract)
    title_words = _content_words(doc.get("title"))
    m["abstract_overlap"] = round(len(abs_words & body_words) / len(abs_words), 2) if len(abs_words) >= 15 else None
    m["title_overlap"] = round(len(title_words & body_words) / len(title_words), 2) if len(title_words) >= 3 else None
    if n_words >= 50 and m["abstract_overlap"] is not None and m["abstract_overlap"] < 0.35 \
            and (m["title_overlap"] is None or m["title_overlap"] < 0.5):
        flags.add("text_mismatch")
    # The abstract the parser found in the file vs the official one (skipped when the export fell back to the
    # official abstract, i.e. both are the same text)
    file_abstract = doc.get("abstract_extracted", doc.get("abstract")) or ""
    own_abs = _content_words(file_abstract)
    m["abstract_match"] = None
    if len(own_abs) >= 15 and len(abs_words) >= 15 and \
            " ".join(_WORD.findall(file_abstract.lower())) != " ".join(_WORD.findall(listing_abstract.lower())):
        m["abstract_match"] = round(len(abs_words & own_abs) / len(abs_words), 2)
        if m["abstract_match"] < 0.3:
            flags.add("text_mismatch")
    # Another paper's DOI from the same series printed in the text (page stamp of the wrong PDF)
    own = (doc.get("doi") or "").lower()
    series = re.match(r"(10\.\d+/[a-z]*)", own)
    foreign = sorted({d.lower().rstrip(".") for d in _DOI.findall(body)} - {own})
    if series and doc.get("parser") in ("grobid", "pymupdf", "pdf_only", None):
        foreign = [d for d in foreign if d.startswith(series.group(1)) and own not in body.lower()]
        if foreign:
            flags.add("text_mismatch")
    else:
        foreign = []
    m["foreign_doi"] = ";".join(foreign[:3])
    if m["boilerplate_lines"] >= 5:
        flags.add("boilerplate")
    if m["numeric_line_share"] >= 0.10 and m["numeric_line_share"] * len(re.split(r"\n+", body)) >= 5:
        flags.add("table_residue")
    if m["ref_like_lines"] >= 10:
        flags.add("refs_in_body")
    if n_words > 20000:
        flags.add("too_long")
    if not (doc.get("abstract") or "").strip():
        flags.add("no_abstract")
    if not doc.get("references"):
        flags.add("no_references")
    if not any(s.get("heading") for s in doc.get("sections") or []):
        flags.add("unstructured")
    if ELIGIBILITY_TITLE.search(doc.get("title") or "") or ELIGIBILITY_ABSTRACT.search(doc.get("abstract") or ""):
        flags.add("eligibility_hint")
    return m, flags


def _stratum(flags):
    if flags & set(SEVERE):
        return "severe"
    if flags & set(QUALITY + ELIGIBILITY) - {"unstructured", "no_references"}:
        return "flagged"
    return "clean"


def _rank(seed, pid):
    return zlib.crc32(f"{seed}:{pid}".encode())


def run_validation(ctx, audit_sizes=None, seed=None):
    """Check every exported paper and draw the hand-check sample. Returns the output folder."""
    path = ctx.out / "papers.jsonl"
    if not path.exists():
        log.error("%s not found: run `export` first.", path)
        return None
    seed = ctx.cfg.get("seed", 13) if seed is None else seed
    sizes = dict(audit_sizes or {"severe": 30, "flagged": 30, "clean": 60})
    listing = {r["paper_id"]: meta_abstract(json.loads(r["meta_json"]))
               for r in ctx.state.db.execute("SELECT paper_id, meta_json FROM candidates WHERE status='accepted'")}

    rows, sketches = {}, {}
    by_doi, by_title = defaultdict(list), defaultdict(list)
    n_lines = sum(1 for _ in open(path, encoding="utf-8"))
    with open(path, encoding="utf-8") as f:
        for line in tqdm(f, total=n_lines, desc="check", unit="paper"):
            doc = json.loads(line)
            pid = doc["paper_id"]
            m, flags = check_paper(doc, listing.get(pid, ""))
            rows[pid] = {"paper_id": pid, "venue": doc.get("venue"), "year": doc.get("year"),
                         "parser": doc.get("parser"), "title": doc.get("title"),
                         "text_path": doc.get("text_path") or f"text/{doc.get('venue')}/{pid}.md",
                         **m, "flags": flags, "duplicate_of": ""}
            if doc.get("doi"):
                by_doi[doc["doi"].lower()].append(pid)
            t = _norm_title(doc.get("title"))
            if len(t) > 20:
                by_title[t].append(pid)
            sketches[pid] = sketch(_body(doc))

    def mark(group, flag):
        for pid in group:
            rows[pid]["flags"].add(flag)
            others = [p for p in group if p != pid]
            rows[pid]["duplicate_of"] = ";".join(filter(None, [rows[pid]["duplicate_of"], *others]))
    dup_groups = []
    for group in by_doi.values():
        if len(group) > 1:
            mark(group, "duplicate_doi")
            dup_groups.append(("doi", group, None))
    for group in by_title.values():
        if len(group) > 1:
            mark(group, "duplicate_title")
            dup_groups.append(("title", group, None))
    log.info("Looking for near-duplicate texts among %d papers", len(sketches))
    for a, b, j in near_duplicate_pairs(sketches):
        mark([a, b], "near_duplicate")
        dup_groups.append(("text", [a, b], j))

    for r in rows.values():
        r["stratum"] = _stratum(r["flags"])

    out = ctx.work / "validation" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    _write_flags(out, rows)
    sample = _draw_sample(rows, sizes, seed)
    _write_audit(out, ctx, sample, rows)
    _write_summary(out, rows, dup_groups, sample)
    log.info("Validation written to %s (open summary.md; label audit_sample.csv)", out.resolve())
    return out


def _write_flags(out, rows):
    metric_cols = ["n_words", "n_tokens", "replacement_chars", "long_token_share", "one_char_share", "spaced_runs",
                   "stopword_share", "boilerplate_lines", "numeric_line_share", "ref_like_lines",
                   "abstract_overlap", "title_overlap", "abstract_match", "foreign_doi"]
    cols = ["paper_id", "venue", "year", "parser", "stratum", "flags", "duplicate_of", "title"] + metric_cols
    with open(out / "flags.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows.values():
            row = dict(r)
            row["flags"] = ";".join(sorted(r["flags"]))
            for k in metric_cols:
                if isinstance(row.get(k), float):
                    row[k] = round(row[k], 3)
            w.writerow(row)


def _draw_sample(rows, sizes, seed):
    """Per stratum: round-robin over venues, each venue's papers in a seeded order."""
    sample = []
    for stratum, n in sizes.items():
        by_v = defaultdict(list)
        for r in rows.values():
            if r["stratum"] == stratum:
                by_v[r["venue"]].append(r)
        queues = [sorted(v, key=lambda r: _rank(f"{seed}{stratum}", r["paper_id"])) for _, v in sorted(by_v.items())]
        taken = 0
        while taken < n and any(queues):
            for q in queues:
                if q and taken < n:
                    sample.append(q.pop(0))
                    taken += 1
    return sample


AUDIT_COLS = ["paper_id", "stratum", "venue", "year", "parser", "flags", "title", "text_file",
              "junk (y/n)", "junk_reason", "notes"]
JUNK_REASONS = "not_research | wrong_paper | empty_or_truncated | garbled | not_english | duplicate | other"


def _write_audit(out, ctx, sample, rows):
    counts = Counter(r["stratum"] for r in rows.values())
    with open(out / "audit_sample.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(AUDIT_COLS)
        for r in sample:
            w.writerow([r["paper_id"], r["stratum"], r["venue"], r["year"], r["parser"],
                        ";".join(sorted(r["flags"])), r["title"],
                        str((ctx.out / r["text_path"]).resolve()), "", "", ""])
    (out / "strata.json").write_text(json.dumps(dict(counts)), encoding="utf-8")


def _pct(n, d):
    return f"{100 * n / d:.1f}%" if d else "-"


def _write_summary(out, rows, dup_groups, sample):
    total = len(rows)
    flag_counts = Counter(f for r in rows.values() for f in r["flags"])
    venues = sorted({r["venue"] for r in rows.values()})
    parsers = sorted({r["parser"] for r in rows.values()})
    strata = Counter(r["stratum"] for r in rows.values())
    L = ["# Corpus validation", "",
         f"{total:,} papers checked. Groups for the hand check: "
         + ", ".join(f"{k} {strata[k]:,} ({_pct(strata[k], total)})" for k in ("severe", "flagged", "clean")), "",
         f"**Automatic upper estimate of x:** {_pct(strata['severe'], total)} of papers carry at least one severe flag. "
         "Flags are not proof: the hand check measures how many flagged papers are really junk (and how many "
         "unflagged ones are), then `validate --score` gives the real estimate.", "",
         "## Flags", "", "| flag | kind | papers | share |", "|---|---|---:|---:|"]
    for f in ALL_FLAGS:
        kind = "severe" if f in SEVERE else "quality" if f in QUALITY else "eligibility"
        L.append(f"| {f} | {kind} | {flag_counts.get(f, 0):,} | {_pct(flag_counts.get(f, 0), total)} |")

    def table(key, values):
        L.extend(["", f"## Severe and key flags by {key}", "",
                  "| " + key + " | papers | " + " | ".join(SEVERE + ["boilerplate", "eligibility_hint"]) + " |",
                  "|---|---:|" + "---:|" * (len(SEVERE) + 2)])
        for v in values:
            rs = [r for r in rows.values() if r[key] == v]
            cells = [_pct(sum(1 for r in rs if f in r["flags"]), len(rs)) for f in SEVERE + ["boilerplate", "eligibility_hint"]]
            L.append(f"| {v} | {len(rs):,} | " + " | ".join(cells) + " |")
    table("venue", venues)
    table("parser", parsers)
    if dup_groups:
        L.extend(["", f"## Duplicates ({len(dup_groups)} groups, first 30)", ""])
        for kind, group, j in dup_groups[:30]:
            L.append(f"- {kind}{f' (similarity {j})' if j else ''}: " + ", ".join(
                f"`{p}` ({rows[p]['venue']})" for p in group))
    L.extend(["", "## Hand check", "",
              f"`audit_sample.csv` lists {len(sample)} papers: "
              + ", ".join(f"{k} {c}" for k, c in Counter(r['stratum'] for r in sample).items()) + ".", "",
              "For each paper open `text_file` (and the PDF or publisher page if unsure) and fill in:",
              "- `junk (y/n)`: y if the paper should not be in the corpus as it is",
              f"- `junk_reason` (only for y): {JUNK_REASONS}",
              "- `notes`: anything else, e.g. 'some page headers' for a usable but dirty text", "",
              "Rules of thumb: a usable text with a few page headers or table numbers is NOT junk. A review, "
              "protocol, editorial or opinion piece IS junk (not_research). A text that belongs to another paper, "
              "or misses most of its content, IS junk.", "",
              "Then run: `python -m paper_corpus validate --score <this folder>/audit_sample.csv`"])
    (out / "summary.md").write_text("\n".join(L) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------------------------------- stage 2

def score_audit(audit_csv):
    """Stratified estimate of x from the labelled sample. Returns a dict and writes score.md next to the CSV.

    x = sum_h W_h * p_h, where W_h is stratum h's share of the corpus and p_h the junk rate in its sample.
    Variance = sum_h W_h^2 * p_h(1-p_h)/n_h (normal approximation, finite population ignored). Strata with
    no junk in the sample use a +0.5 continuity adjustment in the variance so the interval isn't zero-width.
    """
    audit_csv = Path(audit_csv)
    strata_total = json.loads((audit_csv.parent / "strata.json").read_text(encoding="utf-8"))
    N = sum(strata_total.values())
    labelled = defaultdict(list)
    reasons = Counter()
    flag_hits = defaultdict(lambda: [0, 0])     # flag -> [junk, labelled]
    unlabelled = 0
    with open(audit_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            v = (r.get("junk (y/n)") or "").strip().lower()
            if v not in ("y", "n", "yes", "no"):
                unlabelled += 1
                continue
            junk = v.startswith("y")
            labelled[r["stratum"]].append(junk)
            if junk:
                reasons[(r.get("junk_reason") or "unspecified").strip() or "unspecified"] += 1
            for fl in filter(None, (r.get("flags") or "").split(";")):
                flag_hits[fl][1] += 1
                flag_hits[fl][0] += junk
    if not labelled:
        raise ValueError("no labelled rows: fill the 'junk (y/n)' column with y or n")
    x, var = 0.0, 0.0
    per = {}
    for h, n_total in strata_total.items():
        lab = labelled.get(h, [])
        W = n_total / N
        if not lab:
            per[h] = {"share": W, "n": 0, "junk": 0, "rate": None}
            continue
        n, k = len(lab), sum(lab)
        p = k / n
        p_var = (k + 0.5) / (n + 1) if k == 0 or k == n else p
        x += W * p
        var += W ** 2 * p_var * (1 - p_var) / n
        per[h] = {"share": W, "n": n, "junk": k, "rate": p}
    missing = [h for h, d in per.items() if d["n"] == 0 and strata_total[h] > 0]
    se = math.sqrt(var)
    res = {"x": x, "ci_low": max(0.0, x - 1.96 * se), "ci_high": min(1.0, x + 1.96 * se), "strata": per,
           "reasons": dict(reasons), "unlabelled": unlabelled, "missing_strata": missing,
           "flag_precision": {f: (j, n) for f, (j, n) in flag_hits.items()}}
    L = ["# Junk-rate estimate", "",
         f"**x = {100 * x:.1f}%** (95% CI {100 * res['ci_low']:.1f}% to {100 * res['ci_high']:.1f}%) "
         f"of {N:,} papers, from {sum(len(v) for v in labelled.values())} labelled papers.", ""]
    if missing:
        L += [f"Warning: no labels yet for stratum {', '.join(missing)}; x ignores it and is too low.", ""]
    if unlabelled:
        L += [f"{unlabelled} sampled papers are not labelled yet.", ""]
    L += ["| group | share of corpus | labelled | junk | junk rate |", "|---|---:|---:|---:|---:|"]
    for h, d in per.items():
        L.append(f"| {h} | {100 * d['share']:.1f}% | {d['n']} | {d['junk']} | "
                 + (f"{100 * d['rate']:.0f}%" if d["rate"] is not None else "-") + " |")
    L += ["", "Why papers were junk: " + (", ".join(f"{k} {v}" for k, v in reasons.most_common()) or "none"), "",
          "How often each flag meant junk (in the sample): "
          + ", ".join(f"{f} {j}/{n}" for f, (j, n) in sorted(flag_hits.items()))]
    (audit_csv.parent / "score.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return res
