"""Tests for update_publications.py — covers key generation, deduplication,
normalization, and citation history logic."""

import json
import os
import sys

# Add parent directory to path so we can import the module
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from update_publications import (
    _check_citation_coherence,
    _deduplicate_by_title,
    _merge_manual_and_sort,
    _normalize_title,
    _paper_key,
    _pub_from_stub,
    _publications_regression,
    _top_up_history,
    _history_regression,
    _load_cached_papers,
    _load_cached_pub_details,
    _with_cached_pub_details,
    extract_paper_id,
)
import update_publications
import pytest


@pytest.fixture(autouse=True)
def _no_repo_manual_publications(monkeypatch, request):
    """Unit tests use their own inputs: keep the repository's manual_publications.json (real entries such as a
    just-posted report not yet indexed) out of them, except in the test that checks that file itself."""
    if request.node.name.startswith("test_repo_manual"):
        return
    monkeypatch.setattr(update_publications, "load_manual_publications", lambda: [])


def test_repo_manual_publications_merge_once_and_dedupe_by_title():
    manual = update_publications.load_manual_publications()
    assert manual, "manual_publications.json is expected to hold at least one entry"
    for m in manual:
        assert {"title", "year", "venue", "citationCount", "url", "authors"} <= set(m)
    first = manual[0]
    # Already present under a differently-cased title (as when the source indexes it): no duplicate.
    indexed = dict(first, title=first["title"].lower(), citationCount=3)
    merged = _merge_manual_and_sort([indexed])
    assert [p["title"] for p in merged].count(first["title"]) == 0
    assert len([p for p in merged if p["title"].lower() == first["title"].lower()]) == 1
    # Not yet indexed: added exactly once.
    merged = _merge_manual_and_sort([])
    assert [p["title"] for p in merged].count(first["title"]) == 1


@pytest.mark.parametrize("variant", [
    lambda t: t + ".",                       # trailing period
    lambda t: t.replace(":", " -"),          # different punctuation
    # (Hyphen -> space gives another key, on the page too: paperKey drops punctuation without a space.)
    lambda t: t + ", 2026",                  # trailing year
])
def test_repo_manual_publications_dedupe_by_paper_key(variant):
    first = update_publications.load_manual_publications()[0]
    indexed = dict(first, title=variant(first["title"]), citationCount=3)
    merged = _merge_manual_and_sort([indexed])
    assert len(merged) == 1 and merged[0]["citationCount"] == 3, "the source's record wins; no manual duplicate"


class TestNormalizeTitle:
    def test_basic(self):
        assert _normalize_title("Hello World") == "hello world"

    def test_strips_trailing_year(self):
        assert _normalize_title("Some Paper, 2025") == "some paper"
        assert _normalize_title("Some Paper 2025") == "some paper"

    def test_removes_punctuation(self):
        assert _normalize_title("CRYSTAL: A Multi-Agent System") == "crystal a multiagent system"

    def test_collapses_whitespace(self):
        assert _normalize_title("  lots   of   spaces  ") == "lots of spaces"

    def test_unicode_stripped(self):
        assert _normalize_title("Weighted ℓ1 Ball") == "weighted 1 ball"

    def test_preserves_numbers(self):
        assert _normalize_title("Algorithm 123 for Problem 456") == "algorithm 123 for problem 456"

    def test_does_not_strip_year_in_middle(self):
        assert _normalize_title("Results from 2020 experiments") == "results from 2020 experiments"


class TestPaperKey:
    def test_basic(self):
        key = _paper_key("Hello World")
        assert key == "hello_world"

    def test_truncates_to_60(self):
        long_title = "A" * 100
        assert len(_paper_key(long_title)) == 60

    def test_duplicates_produce_same_key(self):
        t1 = "Unexpected improvements to expected improvement for bayesian optimization, 2025"
        t2 = "Unexpected improvements to expected improvement for bayesian optimization"
        assert _paper_key(t1) == _paper_key(t2)

    def test_punctuation_variants_same_key(self):
        # Note: "multi-agent" becomes "multiagent" (hyphen removed, no space inserted)
        # while "multi agent" stays "multi agent". These are genuinely different.
        t1 = "CRYSTAL: a multi-agent AI system"
        t2 = "CRYSTAL: A multi-agent AI system"
        assert _paper_key(t1) == _paper_key(t2)  # case insensitive


class TestDeduplicateByTitle:
    def test_keeps_higher_citations(self):
        papers = [
            {"title": "Paper A", "citationCount": 10},
            {"title": "Paper A", "citationCount": 50},
        ]
        result = _deduplicate_by_title(papers)
        assert len(result) == 1
        assert result[0]["citationCount"] == 50

    def test_different_titles_kept(self):
        papers = [
            {"title": "Paper A", "citationCount": 10},
            {"title": "Paper B", "citationCount": 20},
        ]
        result = _deduplicate_by_title(papers)
        assert len(result) == 2

    def test_trailing_year_deduplicates(self):
        papers = [
            {"title": "My Paper, 2025", "citationCount": 5},
            {"title": "My Paper", "citationCount": 100},
        ]
        result = _deduplicate_by_title(papers)
        assert len(result) == 1
        assert result[0]["citationCount"] == 100

    def test_punctuation_deduplicates(self):
        papers = [
            {"title": "CRYSTAL: A Multi-Agent System", "citationCount": 38},
            {"title": "CRYSTAL: A Multi-Agent System!", "citationCount": 6},
        ]
        result = _deduplicate_by_title(papers)
        assert len(result) == 1
        assert result[0]["citationCount"] == 38

    def test_empty_list(self):
        assert _deduplicate_by_title([]) == []

    def test_none_citation_count(self):
        papers = [
            {"title": "Paper", "citationCount": None},
            {"title": "Paper", "citationCount": 5},
        ]
        result = _deduplicate_by_title(papers)
        assert len(result) == 1
        assert result[0]["citationCount"] == 5


class TestExtractPaperId:
    def test_extracts_from_url(self):
        url = "https://www.semanticscholar.org/paper/0a1bf4740dc9f02c292d5489c5097cc8da7f4368"
        assert extract_paper_id(url) == "0a1bf4740dc9f02c292d5489c5097cc8da7f4368"

    def test_handles_trailing_slash(self):
        url = "https://www.semanticscholar.org/paper/abc123/"
        assert extract_paper_id(url) == "abc123"

    def test_none_returns_none(self):
        assert extract_paper_id(None) is None

    def test_empty_returns_none(self):
        assert extract_paper_id("") is None


class TestMergeManualAndSort:
    def test_sorts_by_year_then_citations(self):
        pubs = [
            {"title": "Old", "year": 2020, "citationCount": 50},
            {"title": "New", "year": 2024, "citationCount": 10},
            {"title": "New2", "year": 2024, "citationCount": 30},
        ]
        # No manual_publications.json in temp context, so it just sorts
        result = _merge_manual_and_sort(pubs)
        assert result[0]["title"] == "New2"  # 2024, 30 citations
        assert result[1]["title"] == "New"   # 2024, 10 citations
        assert result[2]["title"] == "Old"   # 2020

    def test_handles_none_year(self):
        pubs = [
            {"title": "No year", "year": None, "citationCount": 5},
            {"title": "Has year", "year": 2023, "citationCount": 5},
        ]
        result = _merge_manual_and_sort(pubs)
        assert result[0]["title"] == "Has year"
        assert result[1]["title"] == "No year"


class TestPaperKeyConsistency:
    """Ensure Python _paper_key matches what the JS paperKey function would produce."""

    def test_js_equivalence_cases(self):
        # These test cases should produce the same output in JS and Python
        cases = [
            (
                "Unexpected improvements to expected improvement for bayesian optimization",
                "unexpected_improvements_to_expected_improvement_for_bayesian",
            ),
            (
                "CRYSTAL: a multi-agent AI system for automated mapping of materials' crystal structures",
                "crystal_a_multiagent_ai_system_for_automated_mapping_of_mate",
            ),
            (
                "Accurate and efficient numerical calculation of stable densities via optimized quadrature and asymptotics",
                "accurate_and_efficient_numerical_calculation_of_stable_densi",
            ),
        ]
        for title, expected_key in cases:
            assert _paper_key(title) == expected_key, f"Failed for: {title}"


# ---------------------------------------------------------------------------
# Tests for the Google Scholar pipeline helpers (no network).
# ---------------------------------------------------------------------------


class TestPubFromStub:
    def test_basic_fields(self):
        pub = _pub_from_stub({"bib": {"title": "Hello World", "pub_year": "2023"}, "num_citations": 42})
        assert (pub["title"], pub["year"], pub["citationCount"]) == ("Hello World", 2023, 42)
        assert pub["authors"] == [] and pub["venue"] == "" and pub["url"] == ""

    @pytest.mark.parametrize("bib", [{"title": "T"}, {"title": "T", "pub_year": "n/a"}])
    def test_missing_or_invalid_year_is_none(self, bib):
        pub = _pub_from_stub({"bib": bib})
        assert pub["year"] is None and pub["citationCount"] == 0


class TestTopUpHistory:
    def test_new_citations_go_to_the_newest_years_openalex_has_seen(self):
        assert _top_up_history({"2024": 5, "2025": 5}, {"2024": 9, "2025": 6, "2026": 3}, 15) == {
            "2024": 6, "2025": 6, "2026": 3}

    def test_never_topped_up_past_the_scholar_total(self):
        assert sum(_top_up_history({"2025": 8}, {"2025": 20, "2026": 20}, 10).values()) == 10

    def test_never_drops_scholar_history(self):
        scholar = {"2020": 7, "2021": 3}
        assert _top_up_history(scholar, {"2020": 1}, 30) == scholar  # OpenAlex knows fewer
        assert _top_up_history(scholar, {"2022": 5}, 4) == scholar   # Scholar's total went down
        assert _top_up_history(scholar, {}, 30) == scholar

    def test_paper_without_scholar_history_uses_openalex(self):
        assert _top_up_history({}, {"2026": 2}, 3) == {"2026": 2}
        assert _top_up_history({}, {"2026": 2}, 0) == {}


class TestPublicationsRegression:
    PREV = [{"title": f"Paper {c * 3}"} for c in "abcdefghij"]

    def test_first_run_same_and_added_are_fine(self):
        assert _publications_regression(self.PREV, None) is None
        assert _publications_regression(self.PREV, self.PREV) is None
        assert _publications_regression(self.PREV + [{"title": "New"}], self.PREV) is None

    def test_one_missing_paper_is_flagged_and_named_even_if_others_were_added(self):
        for new in (self.PREV[1:], self.PREV[1:] + [{"title": "New xxx"}, {"title": "New yyy"}]):
            reason = _publications_regression(new, self.PREV)
            assert "1 of 10" in reason and "Paper aaa" in reason and "Paper bbb" not in reason

    def test_retitled_case_and_year_is_not_missing(self):
        new = [{"title": p["title"].upper() + " (2024)"} for p in self.PREV]
        assert _publications_regression(new, self.PREV) is None


class TestS2Citations:
    """Until Dec 2026 the script expected a "total" the API never sends, so it
    stopped after one page and cut every history off at 100 citations."""

    @staticmethod
    def _serve(monkeypatch, n, calls=None):
        def request(url, retries=3):
            q = {k: int(v[0]) for k, v in
                 update_publications.urllib.parse.parse_qs(url.split("?")[1]).items() if k != "fields"}
            if calls is not None:
                calls.append(q)
            end = min(q["offset"] + q["limit"], n)
            page = {"offset": q["offset"],
                    "data": [{"citingPaper": {"year": 2025}} for _ in range(q["offset"], end)]}
            if end < n:
                page["next"] = end
            return page
        monkeypatch.setattr(update_publications, "_make_request", request)
        monkeypatch.setattr(update_publications.time, "sleep", lambda s: None)

    @pytest.mark.parametrize("n", [0, 99, 100, 1000, 2345])
    def test_reads_every_page(self, monkeypatch, n):
        self._serve(monkeypatch, n)
        assert len(update_publications.fetch_citations_for_paper("p")) == n

    def _history(self, tmp_path, monkeypatch, count, saved):
        path = tmp_path / "h.json"
        path.write_text(json.dumps({"papers": {_paper_key("T"): {
            "title": "T", "citationCount": count, "citations_by_year": {"2025": saved}}}}))
        monkeypatch.setattr(update_publications, "S2_HISTORY_PATH", str(path))
        return [{"title": "T", "citationCount": count, "url": "https://x/paper/p"}]

    def test_truncated_history_is_refetched_with_unchanged_count(self, tmp_path, monkeypatch):
        self._serve(monkeypatch, 369)
        pubs = self._history(tmp_path, monkeypatch, count=369, saved=100)
        result = update_publications.fetch_citation_history(pubs)
        assert result["papers"][_paper_key("T")]["citations_by_year"] == {"2025": 369}

    @pytest.mark.parametrize("count,saved", [(369, 350), (100, 100), (30, 20)])
    def test_complete_history_is_not_refetched(self, tmp_path, monkeypatch, count, saved):
        calls = []
        self._serve(monkeypatch, count, calls)
        update_publications.fetch_citation_history(self._history(tmp_path, monkeypatch, count, saved))
        assert calls == []

    def test_failed_fetch_keeps_saved_history(self, tmp_path, monkeypatch):
        pubs = self._history(tmp_path, monkeypatch, count=369, saved=100)

        def fail(url, retries=3):
            raise OSError("HTTP Error 429")
        monkeypatch.setattr(update_publications, "_make_request", fail)
        result = update_publications.fetch_citation_history(pubs)
        assert result["papers"][_paper_key("T")]["citations_by_year"] == {"2025": 100}


def test_s2_key_is_only_sent_to_semantic_scholar(monkeypatch):
    import io
    seen = {}

    def urlopen(req, timeout):
        seen[req.host] = req.get_header("X-api-key")
        return io.BytesIO(b"{}")
    monkeypatch.setattr(update_publications, "S2_API_KEY", "test-key")
    monkeypatch.setattr(update_publications.urllib.request, "urlopen", urlopen)
    update_publications._make_request(update_publications.API_BASE + "/x")
    update_publications._make_request(update_publications.OPENALEX_WORKS_URL)
    assert seen == {"api.semanticscholar.org": "test-key", "api.openalex.org": None}


def test_s2_partial_list_is_not_saved(tmp_path, monkeypatch):
    path = tmp_path / "publications.json"
    saved = json.dumps([{"title": f"Paper {c * 3}", "year": 2024, "citationCount": 1} for c in "abcdefgh"])
    path.write_text(saved)
    monkeypatch.setattr(update_publications, "S2_PUBS_PATH", str(path))
    monkeypatch.setattr(update_publications, "fetch_citation_history", lambda pubs: None)
    monkeypatch.setattr(update_publications, "fetch_all_publications",
                        lambda: [{"title": "Paper aaa", "year": 2024, "citationCount": 2}])
    with pytest.raises(SystemExit) as e:
        update_publications.main_s2()
    assert e.value.code == 1 and path.read_text() == saved
    update_publications.main_s2(allow_shrink=True)
    assert [p["title"] for p in json.loads(path.read_text())] == ["Paper aaa"]


class TestCheckCitationCoherence:
    def _build(self, citedby=100, aggregate=None, papers=None):
        return {
            "citedby": citedby,
            "aggregate": aggregate or {},
            "papers": papers or {},
        }

    def test_all_invariants_ok(self):
        ch = self._build(
            citedby=10,
            aggregate={"2023": 4, "2024": 6},
            papers={"a": {"title": "A", "citationCount": 6, "citations_by_year": {"2024": 6}}},
        )
        issues = _check_citation_coherence(ch, [{"title": "A", "citationCount": 6}])
        assert all(s != "ERROR" for s, _ in issues)
        assert "coherence" in ch
        assert ch["coherence"]["citedby"] == 10
        assert ch["coherence"]["sum_aggregate"] == 10
        assert ch["coherence"]["gap_total_minus_aggregate"] == 0

    def test_chart_exceeds_total_is_error(self):
        ch = self._build(citedby=5, aggregate={"2024": 100})
        issues = _check_citation_coherence(ch, [])
        assert any(s == "ERROR" for s, _ in issues)

    def test_per_paper_sum_exceeds_count_warns(self):
        ch = self._build(
            citedby=100,
            aggregate={"2024": 2},
            papers={"a": {"title": "A", "citationCount": 1, "citations_by_year": {"2024": 5}}},
        )
        issues = _check_citation_coherence(ch, [])
        assert any(s == "WARN" and "per-year sum" in m for s, m in issues)

    def test_run_over_run_info_emitted(self):
        ch = self._build(citedby=100, aggregate={"2024": 10, "2025": 50})
        prev = self._build(citedby=90, aggregate={"2024": 10, "2025": 40})
        issues = _check_citation_coherence(ch, [], prev_cache=prev)
        info_messages = [m for s, m in issues if s == "INFO"]
        assert any("citedby: 90 -> 100" in m for m in info_messages)
        assert any("2025: 40 -> 50" in m for m in info_messages)

    def test_gap_change_below_threshold_no_warn(self):
        # gap stays the same -> no chart-vs-total WARN
        ch = self._build(citedby=100, aggregate={"2024": 80})
        prev = self._build(citedby=98, aggregate={"2024": 78})
        issues = _check_citation_coherence(ch, [], prev_cache=prev)
        assert not any(s == "WARN" and "chart-vs-total gap" in m for s, m in issues)

    def test_large_gap_change_warns(self):
        # Big swing in the gap -> WARN. Old gap = 100-90 = 10, new gap = 100-50 = 50.
        ch = self._build(citedby=100, aggregate={"2024": 50})
        prev = self._build(citedby=100, aggregate={"2024": 90})
        issues = _check_citation_coherence(ch, [], prev_cache=prev)
        assert any(s == "WARN" and "chart-vs-total gap" in m for s, m in issues)

    def test_never_raises_on_empty_input(self):
        # Empty/missing fields should not crash the check.
        issues = _check_citation_coherence({}, [])
        assert isinstance(issues, list)


class TestCachedPapers:
    def test_load_keeps_only_papers_with_history(self, tmp_path):
        path = tmp_path / "h.json"
        path.write_text(json.dumps({"papers": {
            "a": {"title": "A", "citationCount": 3, "citations_by_year": {"2024": 3}},
            "b": {"title": "B", "citationCount": 0, "citations_by_year": {}},
        }}))
        assert set(_load_cached_papers(str(path))) == {"a"}

    def test_load_missing_or_corrupt_file_is_empty(self, tmp_path):
        assert _load_cached_papers(str(tmp_path / "nope.json")) == {}
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        assert _load_cached_papers(str(bad)) == {}


class TestHistoryRegression:
    PREV = {
        "aggregate": {"2024": 60, "2025": 40},
        "papers": {k: {"citations_by_year": {"2024": 1}} for k in "abcd"},
    }

    def test_no_previous_history_never_regresses(self):
        assert _history_regression({"aggregate": {}, "papers": {}}, None) is None

    def test_similar_history_is_fine(self):
        new = {"aggregate": {"2024": 60, "2025": 45}, "papers": dict(self.PREV["papers"])}
        assert _history_regression(new, self.PREV) is None

    def test_empty_history_is_flagged(self):
        # The Dec 2026 failure: every fill failed -> 0 papers, empty aggregate.
        assert _history_regression({"aggregate": {}, "papers": {}}, self.PREV)

    def test_aggregate_collapse_is_flagged(self):
        new = {"aggregate": {"2024": 10}, "papers": dict(self.PREV["papers"])}
        assert "aggregate" in _history_regression(new, self.PREV)


class TestScholarFetch:
    """The profile page has only titles, years and counts; everything else must
    survive from saved data (the Dec 2026 run lost it all)."""

    N = 12

    def _setup(self, tmp_path, monkeypatch, cites_per_year=None, openalex=None, extra_stubs=()):
        hist, pubs, s2 = (tmp_path / n for n in ("h.json", "p.json", "s2.json"))
        prev_papers = {
            _paper_key(f"Paper {i}x"): {
                "title": f"Paper {i}x", "citationCount": 10,
                "citations_by_year": {"2024": 4, "2025": 6},
            }
            for i in range(self.N)
        }
        hist.write_text(json.dumps({"papers": prev_papers, "aggregate": {}}))
        pubs.write_text(json.dumps([
            {"title": f"Paper {i}x", "year": 2024, "venue": f"Venue {i}", "citationCount": 9,
             "url": f"https://example.org/{i}", "authors": ["A Author", "S Ament"], "pdf": ""}
            for i in range(self.N)
        ]))
        s2.write_text(json.dumps([{"title": "Brand new", "year": 2026, "venue": "S2 venue",
                                   "url": "https://s2/new", "authors": ["S2 Author"]}]))
        monkeypatch.setattr(update_publications, "SCHOLAR_HISTORY_PATH", str(hist))
        monkeypatch.setattr(update_publications, "SCHOLAR_PUBS_PATH", str(pubs))
        monkeypatch.setattr(update_publications, "S2_PUBS_PATH", str(s2))
        stubs = [{"bib": {"title": f"Paper {i}x", "pub_year": "2024"}, "num_citations": 11}
                 for i in range(self.N)] + list(extra_stubs)
        author = {"publications": stubs, "citedby": 132, "cites_per_year": cites_per_year or {}}

        def fetch_openalex():
            if openalex is None:
                raise OSError("OpenAlex is down")
            return openalex
        monkeypatch.setattr(update_publications, "_setup_scholar_proxy", lambda m: "direct")
        monkeypatch.setattr(update_publications, "_fetch_with_proxy_fallback", lambda m: author)
        monkeypatch.setattr(update_publications, "fetch_openalex_history", fetch_openalex)
        return hist, prev_papers

    def test_openalex_failure_keeps_history_with_fresh_counts(self, tmp_path, monkeypatch):
        _, prev = self._setup(tmp_path, monkeypatch)
        _, history = update_publications.fetch_from_google_scholar("direct")
        assert set(history["papers"]) == set(prev)
        for paper in history["papers"].values():
            assert paper["citations_by_year"] == {"2024": 4, "2025": 6}
            assert paper["citationCount"] == 11
        assert history["aggregate"] == {"2024": 4 * self.N, "2025": 6 * self.N}
        assert history["aggregate_source"] == "paper_sum"

    def test_openalex_tops_up_and_repeated_runs_do_not_accumulate(self, tmp_path, monkeypatch):
        key = _paper_key("Paper 0x")
        hist, prev = self._setup(tmp_path, monkeypatch, openalex={key: {"2026": 5}})
        for _ in range(3):
            _, history = update_publications.fetch_from_google_scholar("direct")
            assert history["papers"][key]["citations_by_year"] == {"2024": 4, "2025": 6, "2026": 1}
            assert history["papers"][key]["scholar_by_year"] == prev[key]["citations_by_year"]
            hist.write_text(json.dumps(history))
        # A later outage reuses the saved OpenAlex counts.
        def down():
            raise OSError
        monkeypatch.setattr(update_publications, "fetch_openalex_history", down)
        _, history = update_publications.fetch_from_google_scholar("direct")
        assert history["papers"][key]["citations_by_year"] == {"2024": 4, "2025": 6, "2026": 1}

    def test_keeps_saved_details_and_history_of_unlisted_papers(self, tmp_path, monkeypatch):
        hist, prev = self._setup(tmp_path, monkeypatch)
        data = json.loads(hist.read_text())
        data["papers"]["gone"] = {"title": "Gone", "citationCount": 1, "citations_by_year": {"2020": 1}}
        hist.write_text(json.dumps(data))
        publications, history = update_publications.fetch_from_google_scholar("direct")
        assert len(publications) == self.N
        for p in publications:
            assert p["authors"] == ["A Author", "S Ament"] and p["venue"].startswith("Venue ")
            assert p["url"].startswith("https://example.org/") and p["citationCount"] == 11
        assert history["papers"]["gone"] == data["papers"]["gone"]

    def test_new_paper_gets_details_from_semantic_scholar(self, tmp_path, monkeypatch):
        self._setup(tmp_path, monkeypatch, extra_stubs=[{"bib": {"title": "Brand New"}, "num_citations": 0}])
        publications, _ = update_publications.fetch_from_google_scholar("direct")
        new = next(p for p in publications if p["title"] == "Brand New")
        assert (new["authors"], new["venue"], new["year"]) == (["S2 Author"], "S2 venue", 2026)

    def test_uses_author_chart_for_aggregate(self, tmp_path, monkeypatch):
        self._setup(tmp_path, monkeypatch, cites_per_year={2024: 50, 2025: 82})
        _, history = update_publications.fetch_from_google_scholar("direct")
        assert history["aggregate"] == {"2024": 50, "2025": 82}
        assert history["aggregate_source"] == "author_chart"


def test_openalex_history_keeps_larger_of_duplicate_versions(monkeypatch):
    works = {"results": [
        {"title": "T", "counts_by_year": [{"year": 2025, "cited_by_count": 3}]},
        {"title": "t (2024)", "counts_by_year": [{"year": 2025, "cited_by_count": 7}]},
        {"title": None, "counts_by_year": [{"year": 2025, "cited_by_count": 9}]},
        {"title": "Uncited", "counts_by_year": []},
    ]}
    monkeypatch.setattr(update_publications, "_make_request", lambda url: works)
    assert update_publications.fetch_openalex_history() == {"t": {"2025": 7}}


class TestCachedPubDetails:
    def test_fills_only_empty_fields(self):
        cached = {_paper_key("T"): {"title": "T", "authors": ["Old"], "venue": "V", "url": "u", "year": 2020}}
        fresh = {"title": "T", "authors": ["New"], "venue": "", "url": "", "year": None, "citationCount": 5}
        merged = _with_cached_pub_details(fresh, cached)
        assert merged["authors"] == ["New"]
        assert merged["venue"] == "V" and merged["url"] == "u" and merged["year"] == 2020
        assert merged["citationCount"] == 5
        assert fresh["venue"] == ""  # input not mutated

    def test_unknown_paper_unchanged(self):
        pub = {"title": "Nope", "authors": []}
        assert _with_cached_pub_details(pub, {}) is pub

    def test_load_tolerates_bad_files(self, tmp_path):
        assert _load_cached_pub_details(str(tmp_path / "missing.json")) == {}
        f = tmp_path / "obj.json"
        f.write_text(json.dumps({"not": "a list"}))
        assert _load_cached_pub_details(str(f)) == {}
        f.write_text(json.dumps([{"title": "A"}, "junk", {"no_title": 1}]))
        assert list(_load_cached_pub_details(str(f))) == [_paper_key("A")]


class TestLoadCachedPapersMalformed:
    def test_null_papers_and_non_dict_entries(self, tmp_path):
        f = tmp_path / "h.json"
        f.write_text(json.dumps({"papers": None}))
        assert _load_cached_papers(str(f)) == {}
        f.write_text(json.dumps({"papers": {"a": None, "b": "x", "c": {"citations_by_year": {"2024": 1}}}}))
        assert set(_load_cached_papers(str(f))) == {"c"}
        f.write_text(json.dumps([1, 2]))
        assert _load_cached_papers(str(f)) == {}


class TestScholarMainKeepsSavedFiles:
    """main() must leave the saved files byte-for-byte in place when the fetch
    fails, is interrupted, or returns far less data."""

    # Deliberately not json.dump(indent=2) output, so any rewrite shows.
    PREV_RAW = (
        '{"papers": {"a": {"title": "A", "citationCount": 100, "citations_by_year": {"2024": 100}}},'
        ' "aggregate": {"2024": 100}, "citedby": 100}\n'
    )
    PREV_PUBS = json.dumps([{"title": f"Paper {c * 3}", "year": 2024, "citationCount": 1} for c in "abcd"])

    def _setup(self, tmp_path, monkeypatch, fetch, *flags):
        hist = tmp_path / "h.json"
        pubs = tmp_path / "p.json"
        hist.write_text(self.PREV_RAW)
        pubs.write_text(self.PREV_PUBS)
        monkeypatch.setattr(update_publications, "SCHOLAR_HISTORY_PATH", str(hist))
        monkeypatch.setattr(update_publications, "SCHOLAR_PUBS_PATH", str(pubs))
        monkeypatch.setattr(update_publications, "fetch_from_google_scholar", fetch)
        monkeypatch.setattr(sys, "argv", ["update_publications.py", "--source", "scholar", *flags])
        return hist, pubs

    GOOD = {"citedby": 120, "aggregate": {"2024": 100, "2025": 20}, "aggregate_source": "author_chart",
            "papers": {"a": {"title": "A", "citationCount": 120, "citations_by_year": {"2024": 100, "2025": 20}}}}

    def test_history_collapse_is_not_saved(self, tmp_path, monkeypatch):
        hist, _ = self._setup(tmp_path, monkeypatch, lambda proxy_mode: (
            json.loads(self.PREV_PUBS), {"citedby": 100, "aggregate": {}, "papers": {}}))
        with pytest.raises(SystemExit) as e:
            update_publications.main()
        assert e.value.code == 1
        assert hist.read_text() == self.PREV_RAW

    def test_partial_publication_list_is_not_saved(self, tmp_path, monkeypatch):
        def fetch(proxy_mode):
            return json.loads(self.PREV_PUBS)[:1], dict(self.GOOD)
        hist, pubs = self._setup(tmp_path, monkeypatch, fetch)
        with pytest.raises(SystemExit) as e:
            update_publications.main()
        assert e.value.code == 1
        assert hist.read_text() == self.PREV_RAW and pubs.read_text() == self.PREV_PUBS
        self._setup(tmp_path, monkeypatch, fetch, "--allow-shrink")
        update_publications.main()
        assert len(json.loads(pubs.read_text())) == 1

    @pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
    def test_failed_or_interrupted_fetch_changes_nothing(self, tmp_path, monkeypatch, error):
        def fetch(proxy_mode):
            raise error
        hist, pubs = self._setup(tmp_path, monkeypatch, fetch)
        with pytest.raises(SystemExit if error is RuntimeError else error) as e:
            update_publications.main()
        assert error is KeyboardInterrupt or e.value.code == 1
        assert hist.read_text() == self.PREV_RAW and pubs.read_text() == self.PREV_PUBS

    def test_good_run_writes_new_history(self, tmp_path, monkeypatch):
        hist, _ = self._setup(tmp_path, monkeypatch, lambda proxy_mode: (
            json.loads(self.PREV_PUBS), dict(self.GOOD)))
        update_publications.main()
        written = json.loads(hist.read_text())
        assert written["aggregate"] == self.GOOD["aggregate"] and written["papers"] == self.GOOD["papers"]
        assert not (tmp_path / "h.json.tmp").exists()
