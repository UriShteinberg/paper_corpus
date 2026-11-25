"""v0.5: whole-book splitting, local.yaml, blocked hosts, GROBID reparse, provenance export."""

import csv
import json

from mi_corpus import books, europepmc, pdf, pipeline
from mi_corpus.__main__ import load_config

from test_pipeline import LOREM, cfg, epmc_record  # noqa: F401

PAPERS = [  # (shti id, title, printed pages)
    ("SHTI250001", "Federated learning for sepsis prediction across hospitals", "1-5"),
    ("SHTI250002", "A FHIR registry for rare disease patients in Europe", "6-7"),
    ("SHTI250003", "Nurse attitudes towards clinical decision support alerts", "8-12"),
]


def make_book():
    """3 front-matter pages, then the papers at their printed pages. Paper 3 cites paper 1's DOI."""
    import pymupdf
    doc = pymupdf.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"Front matter page {i + 1}. Preface and table of contents.")
    for sid, title, pages in PAPERS:
        a, b = map(int, pages.split("-"))
        for p in range(a, b + 1):
            page = doc.new_page()
            y = 72
            lines = []
            if p == a:
                lines += [title, f"Abstract. A study about {title.lower()}.", "Keywords. informatics",
                          "1. Introduction"]
            lines += [f"[{sid}] " + LOREM[i:i + 85] for i in range(0, 1100, 85)]
            if sid == "SHTI250003" and p == b:
                lines += ["References", "[1] Doe J. Federated sepsis. Stud Health Technol Inform. doi:10.3233/SHTI250001"]
            if p == a:
                lines += [f"doi:10.3233/{sid}"]
            for line in lines:
                page.insert_text((72, y), line, fontsize=8)
                y += 12
    return doc.tobytes()


def shti_cfg(cfg):  # noqa: F811
    cfg["venues"] = {"mie": {"name": "MIE", "query": "SHTI", "year_rule": "volume_map", "volumes": {327: 2025},
                             "route": "pdf", "min_pages": 2, "min_words": 300}}
    cfg["paths"]["books_dir"] = str(cfg["paths"]["work_dir"]).replace("work", "books")
    return cfg


def shti_records():
    recs = []
    for i, (sid, title, pages) in enumerate(PAPERS + [("SHTI250099", "Not in this book at all here", "500-504")]):
        r = epmc_record(300 + i, "Stud Health", 2025, pmcid=False, volume="327", pages=pages, title=title)
        r["doi"] = f"10.3233/{sid.lower()}"
        recs.append(r)
    return recs


def test_book_split(cfg, monkeypatch, tmp_path):  # noqa: F811
    cfg = shti_cfg(cfg)
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(shti_records()))
    ctx = pipeline.Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert ctx.state.count("mie", eligible=1) == 4
    (books.books_dir(ctx) / "SHTI327.pdf").write_bytes(make_book())

    res = books.split(ctx, False, pipeline.process_pdf_bytes)
    assert res["accepted"] == 3
    by_title = {}
    for r in ctx.state.rows("accepted"):
        d = json.loads((ctx.work / "parsed" / f"{r['paper_id']}.json").read_text())
        by_title[d["title"]] = d
        assert r["via"] == "book:SHTI327.pdf" and r["parser"] == "pymupdf"
    texts = {d["paper_id"]: d["full_text"] for d in by_title.values()}
    # each paper holds only its own pages
    assert all("[SHTI250002]" not in t for pid, t in texts.items() if "250002" not in pid)
    t2 = texts["10_3233_shti250002"]
    assert "[SHTI250002]" in t2 and "[SHTI250001]" not in t2 and "[SHTI250003]" not in t2
    # the paper absent from the book stays pending for the normal route
    assert ctx.state.count("mie", "pending") == 1
    # running again does nothing new (idempotent)
    assert books.split(ctx, False, pipeline.process_pdf_bytes) == {}


def test_book_download(cfg, monkeypatch):  # noqa: F811
    cfg = shti_cfg(cfg)
    cfg["venues"]["mie"]["volumes"] = {327: 2025, 336: 2026}
    ctx = pipeline.Ctx(cfg)
    monkeypatch.setattr(ctx.http, "fetch_robust", lambda url: (
        (b"%PDF-1.7" + b"x" * 200_000, url, "direct") if url.endswith("SHTI327") else (None, url, "blocked")))
    missing = books.download(ctx)
    assert (books.books_dir(ctx) / "SHTI327.pdf").exists()
    assert missing == [(336, "https://ebooks.iospress.nl/pdf/doi/10.3233/SHTI336")]


def test_reparse_with_grobid(cfg, monkeypatch):  # noqa: F811
    cfg = shti_cfg(cfg)
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(shti_records()))
    ctx = pipeline.Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    (books.books_dir(ctx) / "SHTI327.pdf").write_bytes(make_book())
    books.split(ctx, False, pipeline.process_pdf_bytes)
    body = " ".join(["word"] * 400)
    tei = f"""<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt><title>T</title></titleStmt>
      </fileDesc></teiHeader><text><body><div><head n="1">Introduction</head><p>{body}</p></div></body></text></TEI>"""
    monkeypatch.setattr(pdf, "grobid_alive", lambda http, base: True)
    monkeypatch.setattr(pdf, "grobid_tei", lambda http, base, b: tei.encode())
    pipeline.reparse(ctx)
    parsers = {r["parser"] for r in ctx.state.rows("accepted")}
    assert parsers == {"grobid"}


def test_local_yaml_overrides(tmp_path):
    (tmp_path / "config.yaml").write_text("contact_email: 'your.name@x'\nrate_limits: {default: 0.5, a: 1}\n")
    (tmp_path / "local.yaml").write_text("contact_email: 'uri@bgu'\nrate_limits: {a: 2}\n")
    c = load_config(tmp_path / "config.yaml")
    assert c["contact_email"] == "uri@bgu" and c["rate_limits"] == {"default": 0.5, "a": 2}


def test_pmc_website_blocked():
    class H:
        def get_json(self, u, params=None):
            return {"oa_locations": [{"url_for_pdf": "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/pdf/x.pdf"},
                                     {"url_for_pdf": "https://europepmc.org/articles/PMC1?pdf=render"},
                                     {"url_for_pdf": "https://repo.uni.edu/x.pdf"}]}

        def fetch_robust(self, u):
            return None, u, "x"
    urls = list(pdf.candidate_pdf_urls(H(), "10.3233/x", "e"))
    assert urls[0] == "https://repo.uni.edu/x.pdf"
    assert not any("ncbi" in u or "europepmc" in u for u in urls)


def test_provenance_export(cfg, monkeypatch):  # noqa: F811
    cfg = shti_cfg(cfg)
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(shti_records()))
    ctx = pipeline.Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    (books.books_dir(ctx) / "SHTI327.pdf").write_bytes(make_book())
    books.split(ctx, False, pipeline.process_pdf_bytes)
    pipeline.export(ctx)
    cand = list(csv.DictReader(open(ctx.out / "provenance/candidates.csv")))
    assert len(cand) == 4 and {c["status"] for c in cand} == {"accepted", "pending"}
    audit = list(csv.DictReader(open(ctx.out / "provenance/audit_sample.csv")))
    assert len(audit) == 3 and "is_original_research (y/n)" in audit[0]


def test_search_incomplete_is_loud(monkeypatch):
    import pytest
    from mi_corpus.http import Http
    http = Http("t@x.org", {"default": 0})
    pages = iter([{"hitCount": 3, "nextCursorMark": "c1", "resultList": {"result": [{"id": 1}, {"id": 2}]}}])
    monkeypatch.setattr(http, "get_json", lambda url, params=None, timeout=None: next(pages, None))
    got = []
    with pytest.raises(europepmc.SearchIncomplete):
        for r in europepmc.search_all(http, "Q"):
            got.append(r)
    assert len(got) == 2


def test_enumerate_keeps_other_venues_when_one_search_fails(cfg, monkeypatch):  # noqa: F811
    cfg["venues"] = {"a": {"name": "A", "query": "A", "year_rule": "pub_year", "route": "pmc"},
                     "b": {"name": "B", "query": "B", "year_rule": "pub_year", "route": "pmc"}}

    def search(http, q, desc=""):
        if q.startswith("(B"):
            raise europepmc.SearchIncomplete("boom")
        return iter([epmc_record(1, "A", 2025)])
    monkeypatch.setattr(europepmc, "search_all", search)
    ctx = pipeline.Ctx(cfg)
    assert pipeline.enumerate_candidates(ctx) == ["b"]
    assert ctx.state.count("a", eligible=1) == 1 and ctx.state.count("b") == 0


def test_search_small_hitcount_gap_is_ok(monkeypatch):
    from mi_corpus.http import Http
    http = Http("t@x.org", {"default": 0})
    pages = iter([{"hitCount": 102, "nextCursorMark": "c1", "resultList": {"result": [{"id": i} for i in range(100)]}},
                  {"hitCount": 102, "nextCursorMark": "c1", "resultList": {"result": []}}])
    monkeypatch.setattr(http, "get_json", lambda url, params=None, timeout=None: next(pages, None))
    assert len(list(europepmc.search_all(http, "Q"))) == 100


def test_book_only_takes_its_own_volume_and_repairs(cfg, monkeypatch):  # noqa: F811
    """A paper from another volume whose pages fall inside the book and whose generic title words appear
    on that page must not be cut from this book; earlier wrong matches are undone."""
    cfg = shti_cfg(cfg)
    cfg["venues"]["mie"]["volumes"] = {327: 2025, 316: 2024}
    other = epmc_record(399, "Stud Health", 2024, pmcid=False, volume="316", pages="8-12",
                        title="Nurse attitudes towards clinical decision support alerts")   # same words as paper 3
    other["doi"] = "10.3233/shti240777"
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(shti_records() + [other]))
    ctx = pipeline.Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    pid_other = "10_3233_shti240777"
    # simulate a wrong match left by v0.5.2
    ctx.state.set_status(pid_other, "accepted", "", "pymupdf", "book:SHTI327.pdf")
    (books.books_dir(ctx) / "SHTI327.pdf").write_bytes(make_book())
    books.split(ctx, False, pipeline.process_pdf_bytes)
    row = ctx.state.db.execute("SELECT status, reason FROM candidates WHERE paper_id=?", (pid_other,)).fetchone()
    assert tuple(row) == ("failed", "book_mismatch_reset")
    assert ctx.state.count("mie", "accepted") == 3      # only the three volume-327 papers
