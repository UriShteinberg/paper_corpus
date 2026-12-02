"""Whole-volume splitting, GROBID reparse, provenance export and the grobid-trial report."""

import csv
import json

from conftest import with_venues
from data import epmc_record, make_book, shti_records, tei
from paper_corpus.core import pipeline
from paper_corpus.core.context import Ctx
from paper_corpus.fulltext import volumes
from paper_corpus.grobid_trial import run_trial
from paper_corpus.parsers import grobid
from paper_corpus.sources import europepmc

SHTI_FILES = {"doi_pattern": r"10\.3233/\s*(SHTI\s*\d{6})",
              "download_url": "https://ebooks.iospress.nl/pdf/doi/10.3233/SHTI{volume}",
              "file_name": "SHTI{volume}.pdf"}


def shti_cfg(cfg, vols=None):
    return with_venues(cfg, {"mie": {"name": "MIE", "listing": {"source": "europepmc", "query": "SHTI"},
                                     "year_rule": "volume_map", "volumes": vols or {327: 2025},
                                     "fulltext": ["open_pdf"], "volume_files": SHTI_FILES,
                                     "min_pages": 2, "min_words": 300}})


def setup_book(cfg, monkeypatch, extra=()):
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(shti_records() + list(extra)))
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    (volumes.books_dir(ctx) / "SHTI327.pdf").write_bytes(make_book())
    return ctx


def test_book_split(cfg, monkeypatch):
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    assert ctx.state.count("mie", eligible=1) == 4
    res = volumes.split(ctx, False, pipeline.process_pdf_bytes)
    assert res["accepted"] == 3
    texts = {}
    for r in ctx.state.rows("accepted"):
        d = json.loads((ctx.work / "parsed" / f"{r['paper_id']}.json").read_text())
        texts[d["paper_id"]] = d["full_text"]
        assert r["via"] == "book:SHTI327.pdf" and r["parser"] == "pymupdf"
    t2 = texts["10_3233_shti250002"]                      # each paper holds only its own pages
    assert "[SHTI250002]" in t2 and "[SHTI250001]" not in t2 and "[SHTI250003]" not in t2
    assert ctx.state.count("mie", "pending") == 1          # the paper absent from the book stays pending
    assert volumes.split(ctx, False, pipeline.process_pdf_bytes) == {}   # idempotent


def test_book_download(cfg, monkeypatch):
    ctx = Ctx(shti_cfg(cfg, {327: 2025, 336: 2026}))
    monkeypatch.setattr(ctx.http, "fetch_robust", lambda url: (
        (b"%PDF-1.7" + b"x" * 200_000, url, "direct") if url.endswith("SHTI327") else (None, url, "blocked")))
    missing = volumes.download(ctx)
    assert (volumes.books_dir(ctx) / "SHTI327.pdf").exists()
    assert missing == [(336, "https://ebooks.iospress.nl/pdf/doi/10.3233/SHTI336")]


def test_book_only_takes_its_own_volume_and_repairs(cfg, monkeypatch):
    other = epmc_record(399, "Stud Health", 2024, pmcid=False, volume="316", pages="8-12",
                        title="Nurse attitudes towards clinical decision support alerts")   # same words as paper 3
    other["doi"] = "10.3233/shti240777"
    ctx = setup_book(shti_cfg(cfg, {327: 2025, 316: 2024}), monkeypatch, [other])
    pid_other = "10_3233_shti240777"
    ctx.state.set_status(pid_other, "accepted", "", "pymupdf", "book:SHTI327.pdf")   # a wrong match from v0.5.2
    volumes.split(ctx, False, pipeline.process_pdf_bytes)
    row = ctx.state.get(pid_other)
    assert (row["status"], row["reason"]) == ("failed", "book_mismatch_reset")
    assert ctx.state.count("mie", "accepted") == 3


def test_reparse_with_grobid_in_parallel(cfg, monkeypatch):
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    volumes.split(ctx, False, pipeline.process_pdf_bytes)
    sent = []
    monkeypatch.setattr(grobid, "alive", lambda base: True)
    monkeypatch.setattr(grobid, "process", lambda base, pdf, timeout=180: sent.append(pdf[:5]) or tei(400))
    changes = pipeline.reparse(ctx, workers=3)
    assert len(sent) == 3 and set(sent) == {b"%PDF-"}
    assert {r["parser"] for r in ctx.state.rows("accepted")} == {"grobid"}
    assert changes == {"accepted->accepted (grobid)": 3}
    d = json.loads((ctx.work / "parsed" / "10_3233_shti250001.json").read_text())
    assert [s["heading"] for s in d["sections"]] == ["Introduction", "Methods"]
    assert d["retrieved_via"] == "book:SHTI327.pdf"


def test_reparse_can_reject_and_keeps_failures(cfg, monkeypatch):
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    volumes.split(ctx, False, pipeline.process_pdf_bytes)
    monkeypatch.setattr(grobid, "alive", lambda base: True)
    answers = iter([tei(100), None, tei(400)])          # too short, GROBID failure, fine
    monkeypatch.setattr(grobid, "process", lambda base, pdf, timeout=180: next(answers))
    changes = pipeline.reparse(ctx, workers=1)
    assert changes == {"accepted->rejected (grobid)": 1, "grobid_failed_kept_as_is": 1,
                       "accepted->accepted (grobid)": 1}


def test_reparse_without_grobid_does_nothing(cfg, monkeypatch):
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    volumes.split(ctx, False, pipeline.process_pdf_bytes)
    assert pipeline.reparse(ctx) is None
    assert {r["parser"] for r in ctx.state.rows("accepted")} == {"pymupdf"}


def test_provenance_export(cfg, monkeypatch):
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    volumes.split(ctx, False, pipeline.process_pdf_bytes)
    pipeline.export(ctx)
    cand = list(csv.DictReader(open(ctx.out / "provenance/candidates.csv")))
    assert len(cand) == 4 and {c["status"] for c in cand} == {"accepted", "pending"}
    audit = list(csv.DictReader(open(ctx.out / "provenance/audit_sample.csv")))
    assert len(audit) == 3 and "is_original_research (y/n)" in audit[0]


def test_grobid_trial_report(cfg, monkeypatch):
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    volumes.split(ctx, False, pipeline.process_pdf_bytes)
    assert run_trial(ctx, n=2) is None                   # GROBID not running: clear refusal, no output
    monkeypatch.setattr(grobid, "alive", lambda base: True)
    monkeypatch.setattr(grobid, "process", lambda base, pdf, timeout=180: tei(400, ("Introduction", "Methods", "Results")))
    out = run_trial(ctx, n=2)
    rows = list(csv.DictReader(open(out / "comparison.csv")))
    assert len(rows) == 2
    r = rows[0]
    assert r["grobid_headed"] == "3" and r["pymupdf_headed"] == "0"
    assert r["status_if_grobid"] == "accepted" and float(r["grobid_seconds"]) >= 0
    report = (out / "report.md").read_text()
    assert "# GROBID trial" in report and "Introduction" in report
    pid = r["paper_id"]
    for suffix in (".pdf", ".pymupdf.md", ".grobid.md", ".tei.xml"):
        assert (out / "papers" / f"{pid}{suffix}").exists()
    assert {x["parser"] for x in ctx.state.rows("accepted")} == {"pymupdf"}   # the trial changed nothing


def test_reparse_stops_cleanly_on_ctrl_c(cfg, monkeypatch):
    import pytest
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    volumes.split(ctx, False, pipeline.process_pdf_bytes)
    monkeypatch.setattr(grobid, "alive", lambda base: True)
    monkeypatch.setattr(grobid, "process", lambda base, pdf, timeout=180: tei(400))
    real = pipeline.process_pdf_bytes
    calls = []

    def interrupt_on_second(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*a, **k)
    monkeypatch.setattr(pipeline, "process_pdf_bytes", interrupt_on_second)
    with pytest.raises(KeyboardInterrupt):
        pipeline.reparse(ctx, workers=1)
    parsers_now = sorted(r["parser"] for r in ctx.state.rows("accepted"))
    assert parsers_now == ["grobid", "pymupdf", "pymupdf"]     # the first paper is saved, the rest untouched
    monkeypatch.setattr(pipeline, "process_pdf_bytes", real)
    calls_before = []
    monkeypatch.setattr(grobid, "process", lambda base, pdf, timeout=180: calls_before.append(1) or tei(400))
    assert pipeline.reparse(ctx, workers=2) == {"accepted->accepted (grobid)": 3}   # rerun covers all 3
    assert len(calls_before) == 2      # the paper already done is re-read from its cached TEI, not sent again


def test_trial_boilerplate_metric_sees_running_headers():
    """PyMuPDF keeps running headers and page numbers; the trial's boilerplate count must notice them."""
    import pymupdf
    from data import LOREM
    from paper_corpus.grobid_trial import _boilerplate
    from paper_corpus.parsers import pymupdf_text
    doc = pymupdf.open()
    for p in range(4):
        page = doc.new_page()
        page.insert_text((72, 40), "J. Doe et al. / Federated Learning for Sepsis Prediction", fontsize=8)
        page.insert_textbox(pymupdf.Rect(72, 80, 520, 760), LOREM, fontsize=9)
        page.insert_text((300, 800), str(100 + p), fontsize=8)
    d = pymupdf_text.parse(doc.tobytes())
    body = d["sections"][0]["text"]
    assert _boilerplate(body) >= 6                  # 4 repeated headers + page numbers
    assert _boilerplate("Intro paragraph.\n\nMethods paragraph.") == 0


def test_books_replace_direct(cfg, monkeypatch):
    ctx = setup_book(shti_cfg(cfg), monkeypatch)
    pid = "10_3233_shti250002"
    ctx.state.set_status(pid, "accepted", "", "pymupdf", "direct")           # came from a repository copy
    assert volumes.split(ctx, False, pipeline.process_pdf_bytes)["accepted"] == 2
    assert ctx.state.get(pid)["via"] == "direct"                              # default: left alone
    assert volumes.split(ctx, False, pipeline.process_pdf_bytes, replace_direct=True)["accepted"] == 1
    assert ctx.state.get(pid)["via"] == "book:SHTI327.pdf"


def test_reparse_xml_from_cache(cfg, monkeypatch):
    from conftest import with_venues
    from data import JATS_RESEARCH, epmc_record
    cfg = with_venues(cfg, {"jx": {"name": "J", "listing": {"source": "europepmc", "query": "JX"}, "fulltext": ["pmc"]}},
                      target_total=2)
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter([epmc_record(i, "J", 2025) for i in range(2)]))
    monkeypatch.setattr(europepmc, "fulltext_xml", lambda http, pmcid: JATS_RESEARCH)
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    pipeline.fetch(ctx)
    pid = ctx.state.rows("accepted")[0]["paper_id"]
    (ctx.work / "cache/xml" / f"{pid}.xml").write_bytes(
        JATS_RESEARCH.replace(b"We used <inline-formula><tex-math>x</tex-math></inline-formula> models.",
                              b"We used <inline-formula><tex-math>\\documentclass{minimal}\\begin{document}$$y$$\\end{document}</tex-math></inline-formula> models."))
    assert pipeline.reparse_xml(ctx) == {"accepted->accepted (jats)": 2}
    text = json.loads((ctx.work / "parsed" / f"{pid}.json").read_text())["full_text"]
    assert "We used y models." in text and "documentclass" not in text
