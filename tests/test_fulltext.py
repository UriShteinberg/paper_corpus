"""Full-text fetchers and the HTTP client: blocking, Bright Data, PDF source skipping, Elsevier refusals."""

from types import SimpleNamespace

from paper_corpus.core.http import Http
from paper_corpus.fulltext import Miss, elsevier, open_pdf


class FakeResp:
    def __init__(self, status, body=b"<html>Just a moment...</html>", ctype="text/html"):
        self.status_code, self.content, self.headers, self.url = status, body, {"Content-Type": ctype}, "u"
        self.ok = status < 400


def test_host_block_limit(monkeypatch):
    http = Http("t@x.org", {"default": 0})
    calls = []
    monkeypatch.setattr(http, "get", lambda url, **kw: calls.append(url) or FakeResp(403))
    for i in range(6):
        content, _, via = http.fetch_robust(f"https://blocked.example/p{i}")
        assert content is None
    assert len(calls) == Http.HOST_BLOCK_LIMIT        # stopped hitting the host directly
    assert via == "blocked_or_failed(status=host_blocked)"


def test_unlocker_used_when_blocked(monkeypatch):
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "k")
    monkeypatch.setenv("BRIGHTDATA_ZONE", "z")
    http = Http("t@x.org", {"default": 0})
    monkeypatch.setattr(http, "get", lambda url, **kw: FakeResp(403))
    sent = {}

    def post(url, json=None, headers=None, timeout=None):
        sent.update(json=json, auth=headers["Authorization"])
        return FakeResp(200, b"%PDF-1.7 ...", "application/pdf")
    monkeypatch.setattr(http.s, "post", post)
    content, _, via = http.fetch_robust("https://journals.sagepub.com/doi/pdf/10.3233/x")
    assert content.startswith(b"%PDF") and via == "brightdata"
    assert sent["json"] == {"zone": "z", "url": "https://journals.sagepub.com/doi/pdf/10.3233/x", "format": "raw"}
    assert sent["auth"] == "Bearer k" and http.unlocker_calls == 1


SHTI = {"patterns": ["https://journals.sagepub.com/doi/pdf/{doi}?download=true", "https://ebooks.iospress.nl/pdf/doi/{doi}"],
        "blocked_hosts": open_pdf.DEFAULT_BLOCKED_HOSTS, "use_unpaywall": True, "use_landing_page": True}


def test_pdf_source_skipping():
    class H:
        def __init__(s):
            s.gets = []

        def get_json(s, u, params=None):
            return {"best_oa_location": {"url_for_pdf": f"https://repo.example/{len(s.gets)}.pdf"}}

        def fetch_robust(s, u):
            s.gets.append(u)
            if "repo.example" in u:
                return b"%PDF-1.7", u, "direct"
            return b"<html>not a pdf</html>", u, "direct"

    h, misses = H(), {}
    assert open_pdf.get_pdf(h, {"doi": "10.1/a"}, "e", SHTI, misses)[2] == "direct"   # found in a repository
    h.get_json = lambda u, params=None: None                     # repository gone; publisher pages give HTML
    for i in range(10):
        assert open_pdf.get_pdf(h, {"doi": f"10.1/b{i}"}, "e", SHTI, misses)[0] is None
    assert len(h.gets) == 1 + 3 * open_pdf.MISS_LIMIT            # sagepub, iospress, landing: 5 tries each
    before = len(h.gets)
    open_pdf.get_pdf(h, {"doi": "10.1/c"}, "e", SHTI, misses)
    assert len(h.gets) == before                                  # every source skipped: no network call


def test_pmc_website_never_used():
    class H:
        def get_json(self, u, params=None):
            return {"oa_locations": [{"url_for_pdf": "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/pdf/x.pdf"},
                                     {"url_for_pdf": "https://europepmc.org/articles/PMC1?pdf=render"},
                                     {"url_for_pdf": "https://repo.uni.edu/x.pdf"}]}

        def fetch_robust(self, u):
            return None, u, "x"
    urls = list(open_pdf.candidate_pdf_urls(H(), {"doi": "10.3233/x"}, "e", SHTI, {}))
    assert urls[0] == "https://repo.uni.edu/x.pdf"
    assert not any("ncbi" in u or "europepmc" in u for u in urls)


def test_url_patterns_with_source_id():
    class H:
        def get_json(self, u, params=None):
            raise AssertionError("no DOI: Unpaywall must not be called")

        def fetch_robust(self, u):
            return None, u, "x"
    s = {**SHTI, "patterns": ["https://aclanthology.org/{source_id}.pdf"]}
    assert list(open_pdf.candidate_pdf_urls(H(), {"source_id": "2024.acl-long.1"}, "e", s, {})) == \
        ["https://aclanthology.org/2024.acl-long.1.pdf"]
    f = open_pdf.OpenPDF()
    assert f.can_try({"source_id": "x"}, {"pdf_url_patterns": s["patterns"]}) == (True, "")
    assert f.can_try({"source_id": "x"}, {}) == (False, "no_doi")


def test_elsevier_missing_key(monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    assert elsevier.fetch_xml(None, "10.1016/x", {}) == (None, "no_elsevier_api_key")


def test_elsevier_refusal_remembered_for_the_run(monkeypatch):
    monkeypatch.setenv("ELSEVIER_API_KEY", "k")
    n = []

    class H:
        def get(self, url, **kw):
            n.append(url)
            return FakeResp(403)
    ctx = SimpleNamespace(http=H(), memo={})
    f = elsevier.Elsevier()
    assert f.fetch(ctx, {"doi": "10.1/a"}, {}) == Miss("elsevier_unauthorized_403")
    assert f.fetch(ctx, {"doi": "10.1/b"}, {}) == Miss("elsevier_unauthorized_403")
    assert len(n) == 1


def test_429_pauses_every_worker_for_that_host(monkeypatch):
    """After 'too many requests' the whole host is paused, so parallel workers can't keep hammering it."""
    from paper_corpus.core import http as http_mod
    h = http_mod.Http("e@x.org", {"default": 0})
    slept = []
    monkeypatch.setattr(http_mod.time, "sleep", lambda s: slept.append(round(s)))
    answers = [FakeResp(429), FakeResp(200)]
    monkeypatch.setattr(h.s, "get", lambda *a, **k: answers.pop(0))
    assert h.get("https://export.arxiv.org/api/query").status_code == 200
    assert slept and slept[0] >= 19                   # the retry waited for the host-wide pause
    assert h._hold["export.arxiv.org"] > 0
    slept.clear()
    monkeypatch.setattr(h.s, "get", lambda *a, **k: FakeResp(200))
    h.get("https://other.example/x")
    assert not slept                                  # other hosts are not paused
