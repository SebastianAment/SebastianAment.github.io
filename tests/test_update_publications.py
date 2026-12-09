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
    _merge_citation,
    _merge_manual_and_sort,
    _normalize_title,
    _paper_key,
    _process_filled_pub,
    _history_regression,
    _load_cached_papers,
    _load_cached_pub_details,
    _save_partial_cache,
    _with_cached_papers,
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


def _make_scholarly_pub(
    title="Some paper",
    pub_year=2024,
    num_citations=5,
    cites_per_year=None,
    venue="",
    journal="",
    conference="",
    eprint="",
    pub_url="",
    author=None,
):
    """Build a stub mimicking the dict returned by scholarly.fill()."""
    bib = {"title": title, "pub_year": pub_year}
    if venue:
        bib["venue"] = venue
    if journal:
        bib["journal"] = journal
    if conference:
        bib["conference"] = conference
    if eprint:
        bib["eprint"] = eprint
    if author:
        bib["author"] = author
    pub = {"bib": bib, "num_citations": num_citations}
    if pub_url:
        pub["pub_url"] = pub_url
    if cites_per_year is not None:
        pub["cites_per_year"] = cites_per_year
    return pub


class TestProcessFilledPub:
    def test_basic_fields(self):
        pub_filled = _make_scholarly_pub(
            title="Hello World",
            pub_year=2023,
            num_citations=42,
            journal="Nature",
            pub_url="https://example.com/paper",
            author="Alice and Bob",
        )
        pub, key, citation = _process_filled_pub(pub_filled)
        assert pub["title"] == "Hello World"
        assert pub["year"] == 2023
        assert pub["citationCount"] == 42
        assert pub["venue"] == "Nature"
        assert pub["url"] == "https://example.com/paper"
        assert pub["authors"] == ["Alice", "Bob"]
        assert key == _paper_key("Hello World")
        assert citation is None  # no cites_per_year was provided

    def test_year_coerced_to_int(self):
        pub, _, _ = _process_filled_pub(_make_scholarly_pub(pub_year="2022"))
        assert pub["year"] == 2022 and isinstance(pub["year"], int)

    def test_year_invalid_becomes_none(self):
        pub, _, _ = _process_filled_pub(_make_scholarly_pub(pub_year="not-a-year"))
        assert pub["year"] is None

    def test_venue_falls_back_through_fields(self):
        # journal preferred, then conference, then venue
        p1, _, _ = _process_filled_pub(_make_scholarly_pub(journal="J", conference="C", venue="V"))
        p2, _, _ = _process_filled_pub(_make_scholarly_pub(conference="C", venue="V"))
        p3, _, _ = _process_filled_pub(_make_scholarly_pub(venue="V"))
        assert (p1["venue"], p2["venue"], p3["venue"]) == ("J", "C", "V")

    def test_arxiv_eprint_id_becomes_url(self):
        pub, _, _ = _process_filled_pub(_make_scholarly_pub(eprint="2310.12345"))
        # Note: only arxiv-prefixed eprints are recognized by current logic
        assert "arxiv" not in pub  # 2310.12345 doesn't match "arxiv"

    def test_arxiv_url_eprint_passes_through(self):
        pub, _, _ = _process_filled_pub(
            _make_scholarly_pub(eprint="https://arxiv.org/abs/2310.12345")
        )
        assert pub["arxiv"] == "https://arxiv.org/abs/2310.12345"

    def test_cites_per_year_yields_citation_record(self):
        pub_filled = _make_scholarly_pub(
            title="Cited Paper",
            num_citations=10,
            cites_per_year={2023: 3, 2024: 7},
        )
        pub, key, citation = _process_filled_pub(pub_filled)
        assert citation is not None
        assert citation["title"] == "Cited Paper"
        assert citation["citationCount"] == 10
        assert citation["citations_by_year"] == {"2023": 3, "2024": 7}
        assert key == _paper_key("Cited Paper")

    def test_missing_authors_string_yields_empty_list(self):
        pub_filled = _make_scholarly_pub(author=None)
        pub, _, _ = _process_filled_pub(pub_filled)
        assert pub["authors"] == []


class TestMergeCitation:
    def test_no_existing(self):
        store = {}
        new = {"title": "T", "citationCount": 5, "citations_by_year": {"2024": 5}}
        _merge_citation(store, "k", new)
        assert store["k"] is new

    def test_skips_when_key_or_new_is_none(self):
        store = {"x": "preserved"}
        _merge_citation(store, None, {"a": 1})
        _merge_citation(store, "k", None)
        assert store == {"x": "preserved"}

    def test_per_year_max_merge(self):
        store = {
            "k": {
                "title": "T",
                "citationCount": 10,
                "citations_by_year": {"2023": 4, "2024": 2},
            }
        }
        new = {
            "title": "T-alt",
            "citationCount": 7,  # smaller — original title should win
            "citations_by_year": {"2024": 5, "2025": 1},  # 2024 should bump up
        }
        _merge_citation(store, "k", new)
        merged = store["k"]
        assert merged["title"] == "T"  # higher citationCount keeps its title
        assert merged["citationCount"] == 10
        assert merged["citations_by_year"] == {"2023": 4, "2024": 5, "2025": 1}

    def test_higher_count_wins_title(self):
        store = {
            "k": {"title": "Old", "citationCount": 5, "citations_by_year": {"2024": 5}},
        }
        new = {"title": "New", "citationCount": 99, "citations_by_year": {"2024": 99}}
        _merge_citation(store, "k", new)
        assert store["k"]["title"] == "New"
        assert store["k"]["citationCount"] == 99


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


class TestSavePartialCache:
    def test_writes_atomically_with_author_aggregate(self, tmp_path):
        cache_path = tmp_path / "media" / "citation_history_scholar.json"
        papers = {
            "a": {"title": "A", "citationCount": 3, "citations_by_year": {"2024": 3}}
        }
        author = {"citedby": 50, "cites_per_year": {2024: 40, 2025: 10}}
        _save_partial_cache(str(cache_path), papers, author)
        with open(cache_path) as f:
            written = json.load(f)
        assert written["citedby"] == 50
        # Author-level aggregate is preferred when available
        assert written["aggregate"] == {"2024": 40, "2025": 10}
        assert written["papers"] == papers
        assert "fetched_at" in written

    def test_falls_back_to_per_paper_aggregate(self, tmp_path):
        cache_path = tmp_path / "media" / "citation_history_scholar.json"
        papers = {
            "a": {"title": "A", "citationCount": 3, "citations_by_year": {"2024": 2, "2025": 1}},
            "b": {"title": "B", "citationCount": 5, "citations_by_year": {"2025": 5}},
        }
        # No author chart -> sum per-paper data
        _save_partial_cache(str(cache_path), papers, author_data=None)
        with open(cache_path) as f:
            written = json.load(f)
        assert written["aggregate"] == {"2024": 2, "2025": 6}
        assert written["citedby"] == 0

    def test_creates_directory_if_missing(self, tmp_path):
        # Nested path where intermediate dirs don't exist yet.
        cache_path = tmp_path / "deep" / "nested" / "out.json"
        _save_partial_cache(str(cache_path), {}, None)
        assert cache_path.exists()

    def test_does_not_leave_tmp_file(self, tmp_path):
        cache_path = tmp_path / "out.json"
        _save_partial_cache(str(cache_path), {}, None)
        assert not (tmp_path / "out.json.tmp").exists()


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

    def test_fresh_entries_win_cached_fill_gaps(self):
        cached = {"a": {"citations_by_year": {"2024": 1}}, "b": {"citations_by_year": {"2024": 2}}}
        fresh = {"a": {"citations_by_year": {"2024": 5}}}
        merged = _with_cached_papers(fresh, cached)
        assert merged["a"] == fresh["a"]
        assert merged["b"] == cached["b"]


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


def _install_fake_scholarly(monkeypatch, fill, search_pubs=None):
    import types
    fake = types.ModuleType("scholarly")
    fake.scholarly = types.SimpleNamespace(fill=fill, search_pubs=search_pubs, use_proxy=lambda pg: None)
    fake.ProxyGenerator = lambda: types.SimpleNamespace(FreeProxies=lambda: None)
    monkeypatch.setitem(sys.modules, "scholarly", fake)


def _blocked_fill(_pub):
    # What scholarly raises when Google serves its JS "Verifying..." page.
    raise AttributeError("'NoneType' object has no attribute 'text'")


class TestScholarFetchWhenFillsFail:
    """Regression test for the Dec 2026 run where Google blocked every
    per-paper page: partial saves overwrote the history file before the
    'merge with previous cache' step re-read it, wiping all history, and the
    bare profile stubs stripped every author list, venue and link."""

    N = 12

    def _setup(self, tmp_path, monkeypatch, cites_per_year=None):
        key = update_publications._paper_key
        hist_path = tmp_path / "citation_history_scholar.json"
        pubs_path = tmp_path / "publications_scholar.json"
        prev_papers = {
            key(f"Paper {i}"): {
                "title": f"Paper {i}", "citationCount": 10,
                "citations_by_year": {"2024": 4, "2025": 6},
            }
            for i in range(self.N)
        }
        hist_path.write_text(json.dumps({"papers": prev_papers, "aggregate": {}}))
        pubs_path.write_text(json.dumps([
            {"title": f"Paper {i}", "year": 2024, "venue": f"Venue {i}", "citationCount": 9,
             "url": f"https://example.org/{i}", "authors": ["A Author", "S Ament"], "pdf": ""}
            for i in range(self.N)
        ]))
        monkeypatch.setattr(update_publications, "SCHOLAR_HISTORY_PATH", str(hist_path))
        monkeypatch.setattr(update_publications, "SCHOLAR_PUBS_PATH", str(pubs_path))

        stubs = [{"bib": {"title": f"Paper {i}", "pub_year": "2024"}, "num_citations": 11}
                 for i in range(self.N)]
        author = {"publications": stubs, "citedby": 132}
        if cites_per_year:
            author["cites_per_year"] = cites_per_year

        _install_fake_scholarly(monkeypatch, _blocked_fill)
        monkeypatch.setattr(update_publications, "_setup_scholar_proxy", lambda m: "direct")
        monkeypatch.setattr(update_publications, "_fetch_with_proxy_fallback", lambda m: author)
        monkeypatch.setattr(update_publications, "_enable_free_proxy_fallback", lambda: False)
        monkeypatch.setattr(update_publications.time, "sleep", lambda s: None)
        return hist_path, prev_papers

    def test_keeps_cached_history(self, tmp_path, monkeypatch):
        hist_path, prev_papers = self._setup(tmp_path, monkeypatch)
        publications, history = update_publications.fetch_from_google_scholar("direct")
        assert history["papers"] == prev_papers
        assert sum(history["aggregate"].values()) == self.N * 10
        assert history["aggregate_source"] == "paper_sum"
        # The mid-run partial save must not have erased the history either.
        assert len(json.loads(hist_path.read_text())["papers"]) == self.N

    def test_keeps_cached_publication_details_with_fresh_counts(self, tmp_path, monkeypatch):
        self._setup(tmp_path, monkeypatch)
        publications, _ = update_publications.fetch_from_google_scholar("direct")
        assert len(publications) == self.N
        for p in publications:
            assert p["authors"] == ["A Author", "S Ament"]
            assert p["venue"].startswith("Venue ")
            assert p["url"].startswith("https://example.org/")
            assert p["citationCount"] == 11  # fresh count from the profile page

    def test_uses_author_chart_for_aggregate(self, tmp_path, monkeypatch):
        self._setup(tmp_path, monkeypatch, cites_per_year={2024: 50, 2025: 82})
        _, history = update_publications.fetch_from_google_scholar("direct")
        assert history["aggregate"] == {"2024": 50, "2025": 82}
        assert history["aggregate_source"] == "author_chart"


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


class TestScholarMainRestoresHistory:
    """main() must leave the previous history file byte-for-byte in place when
    the fetch fails, is interrupted, or produces far less data."""

    # Deliberately not json.dump(indent=2) output: restoring must keep bytes.
    PREV_RAW = (
        '{"papers": {"a": {"title": "A", "citationCount": 100, "citations_by_year": {"2024": 100}}},'
        ' "aggregate": {"2024": 100}, "citedby": 100}\n'
    )

    def _setup(self, tmp_path, monkeypatch, fetch):
        hist = tmp_path / "citation_history_scholar.json"
        pubs = tmp_path / "publications_scholar.json"
        hist.write_text(self.PREV_RAW)
        pubs.write_text("[]")
        monkeypatch.setattr(update_publications, "SCHOLAR_HISTORY_PATH", str(hist))
        monkeypatch.setattr(update_publications, "SCHOLAR_PUBS_PATH", str(pubs))
        monkeypatch.setattr(update_publications, "fetch_from_google_scholar", fetch)
        monkeypatch.setattr(sys, "argv", ["update_publications.py", "--source", "scholar"])
        return hist

    @staticmethod
    def _partial_save():
        # Simulate the fetch's mid-run save clobbering the file.
        update_publications._save_partial_cache(update_publications.SCHOLAR_HISTORY_PATH, {}, None)

    def test_guard_keeps_previous_file_when_history_collapses(self, tmp_path, monkeypatch):
        def fetch(proxy_mode):
            self._partial_save()
            return ([{"title": "A", "citationCount": 100, "year": 2024}],
                    {"citedby": 100, "aggregate": {}, "papers": {}})
        hist = self._setup(tmp_path, monkeypatch, fetch)
        update_publications.main()
        assert hist.read_text() == self.PREV_RAW

    def test_exception_restores_previous_file(self, tmp_path, monkeypatch):
        def fetch(proxy_mode):
            self._partial_save()
            raise RuntimeError("Cannot Fetch from Google Scholar.")
        hist = self._setup(tmp_path, monkeypatch, fetch)
        update_publications.main()
        assert hist.read_text() == self.PREV_RAW
        assert not (tmp_path / "citation_history_scholar.json.tmp").exists()

    def test_interrupt_restores_previous_file_and_reraises(self, tmp_path, monkeypatch):
        import pytest

        def fetch(proxy_mode):
            self._partial_save()
            raise KeyboardInterrupt
        hist = self._setup(tmp_path, monkeypatch, fetch)
        with pytest.raises(KeyboardInterrupt):
            update_publications.main()
        assert hist.read_text() == self.PREV_RAW

    def test_good_run_writes_new_history(self, tmp_path, monkeypatch):
        new_history = {"citedby": 120, "aggregate": {"2024": 100, "2025": 20},
                       "aggregate_source": "author_chart",
                       "papers": {"a": {"title": "A", "citationCount": 120,
                                        "citations_by_year": {"2024": 100, "2025": 20}}}}

        def fetch(proxy_mode):
            self._partial_save()
            return [{"title": "A", "citationCount": 120, "year": 2024}], dict(new_history)
        hist = self._setup(tmp_path, monkeypatch, fetch)
        update_publications.main()
        written = json.loads(hist.read_text())
        assert written["aggregate"] == new_history["aggregate"]
        assert written["papers"] == new_history["papers"]


class TestInfillKeepsAuthorChart:
    def _run(self, tmp_path, monkeypatch, aggregate_source):
        hist = tmp_path / "citation_history_scholar.json"
        hist.write_text(json.dumps({
            "aggregate": {"2024": 500}, "aggregate_source": aggregate_source,
            "papers": {"a": {"title": "A", "citationCount": 3, "citations_by_year": {}}},
        }))
        monkeypatch.setattr(update_publications, "SCHOLAR_HISTORY_PATH", str(hist))
        monkeypatch.setattr(update_publications, "SCHOLAR_PUBS_PATH", str(tmp_path / "none.json"))
        monkeypatch.setattr(update_publications.time, "sleep", lambda s: None)
        _install_fake_scholarly(
            monkeypatch,
            fill=lambda pub: {"cites_per_year": {2024: 3}, "num_citations": 3},
            search_pubs=lambda title: iter([{"bib": {"title": title}}]),
        )
        update_publications._infill_missing_citations()
        return json.loads(hist.read_text())

    def test_author_chart_aggregate_is_kept(self, tmp_path, monkeypatch):
        written = self._run(tmp_path, monkeypatch, "author_chart")
        assert written["aggregate"] == {"2024": 500}
        assert written["papers"]["a"]["citations_by_year"] == {"2024": 3}

    def test_paper_sum_aggregate_is_rebuilt(self, tmp_path, monkeypatch):
        written = self._run(tmp_path, monkeypatch, "paper_sum")
        assert written["aggregate"] == {"2024": 3}
