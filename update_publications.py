#!/usr/bin/env python3
"""Fetches publications and citation history, generates JSON data files for
sebastianament.github.io.

Usage (dependencies are managed by uv; see pyproject.toml):
  # Semantic Scholar (default, used by CI weekly):
  uv run python update_publications.py

  # Google Scholar (more comprehensive, run locally):
  uv run python update_publications.py --source scholar

  # With Semantic Scholar API key for higher rate limits:
  S2_API_KEY=your_key uv run python update_publications.py

  # With ScraperAPI key for reliable Google Scholar fetches:
  SCHOLARLY_SCRAPER_API_KEY=your_key uv run python update_publications.py --source scholar

Options:
  --source s2          Semantic Scholar API (default, reliable for CI)
  --source scholar     Google Scholar profile page via `scholarly` (higher counts),
                       with per-paper yearly history topped up from OpenAlex
  --allow-shrink       Save a publication list even if papers disappeared
  --scholar-proxy MODE One of: auto (default), direct, free, scraperapi.
                       'auto' tries direct, then scraperapi (if key), then free.
                       Free proxies often serve cached pages and yield stale
                       per-year counts; prefer 'direct' or 'scraperapi'.

Output files:
  media/publications.json              S2 publications list
  media/citation_history.json          S2 per-paper citation time series
  media/publications_scholar.json      Google Scholar publications list
  media/citation_history_scholar.json  Google Scholar citation time series
"""

import argparse
import html
import json
import os
import re
import sys
import time
import datetime
import urllib.request
import urllib.parse
import urllib.error

# Both Semantic Scholar author profiles (split profile)
# TODO: Go claim the pages and deduplicate
AUTHOR_IDS = ["5966892", "2264465163"]
API_BASE = "https://api.semanticscholar.org/graph/v1"
API_URL = API_BASE + "/author/{}/papers"
CITATION_API_URL = API_BASE + "/paper/{}/citations"
FIELDS = "title,year,venue,citationCount,url,externalIds,authors,citationStyles"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# Optional Semantic Scholar API key (free on request; allows 1 request/second,
# while anonymous requests share one heavily used pool and often get HTTP 429)
S2_API_KEY = os.environ.get("S2_API_KEY")
S2_DELAY = 1.1 if S2_API_KEY else 3  # seconds between requests

# Output paths (defined once and referenced everywhere).
S2_PUBS_PATH = os.path.join(SCRIPT_DIR, "media", "publications.json")
S2_HISTORY_PATH = os.path.join(SCRIPT_DIR, "media", "citation_history.json")
SCHOLAR_PUBS_PATH = os.path.join(SCRIPT_DIR, "media", "publications_scholar.json")
SCHOLAR_HISTORY_PATH = os.path.join(SCRIPT_DIR, "media", "citation_history_scholar.json")


def _make_request(url, retries=3):
    """Make an API request with optional API key and retry on rate limits."""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url)
            if S2_API_KEY and url.startswith(API_BASE):
                req.add_header("x-api-key", S2_API_KEY)
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < retries - 1:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
            else:
                raise


def fetch_papers_for_author(author_id, retries=3):
    params = urllib.parse.urlencode({"fields": FIELDS, "limit": 100})
    url = API_URL.format(author_id) + f"?{params}"
    data = _make_request(url, retries=retries)
    return data["data"]


def fetch_all_publications():
    all_papers = []
    for i, author_id in enumerate(AUTHOR_IDS):
        if i > 0:
            print("  Waiting to avoid rate limits...")
            time.sleep(5)
        print(f"  Fetching from author profile {author_id}...")
        papers = fetch_papers_for_author(author_id)
        print(f"    Found {len(papers)} papers.")
        all_papers.extend(papers)
    return all_papers


def _deduplicate_by_title(items, citation_field="citationCount"):
    """Deduplicate items by normalized title, keeping the one with more citations.

    Google Scholar and Semantic Scholar both list multiple versions of the same
    paper (arXiv preprint + published venue). These share most citers, so we
    keep the entry with the highest citation count.
    """
    seen = {}
    for item in items:
        key = _normalize_title(item.get("title", ""))
        if key in seen:
            if (item.get(citation_field) or 0) > (seen[key].get(citation_field) or 0):
                seen[key] = item
        else:
            seen[key] = item
    return list(seen.values())


def load_manual_publications():
    path = os.path.join(SCRIPT_DIR, "manual_publications.json")
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return []


def process_publications(papers):
    publications = []
    for paper in papers:
        pub = {
            "title": paper.get("title", ""),
            "year": paper.get("year"),
            "venue": paper.get("venue", ""),
            "citationCount": paper.get("citationCount", 0),
            "url": paper.get("url", ""),
            "authors": [a["name"] for a in paper.get("authors", [])],
            "pdf": "",
        }
        ext_ids = paper.get("externalIds") or {}
        if ext_ids.get("ArXiv"):
            pub["arxiv"] = f"https://arxiv.org/abs/{ext_ids['ArXiv']}"
        bibtex = (paper.get("citationStyles") or {}).get("bibtex", "")
        if bibtex:
            pub["bibtex"] = bibtex
        publications.append(pub)

    return _merge_manual_and_sort(publications)


def extract_paper_id(url):
    """Extract Semantic Scholar paper ID from URL."""
    if url:
        return url.rstrip("/").split("/")[-1]
    return None


def fetch_citations_for_paper(paper_id):
    """Fetch all citing papers' years for a given paper, with pagination."""
    years = []
    offset = 0
    limit = 1000  # the API's maximum
    while True:
        params = urllib.parse.urlencode(
            {"fields": "year", "limit": limit, "offset": offset}
        )
        url = CITATION_API_URL.format(paper_id) + f"?{params}"
        data = _make_request(url)
        for entry in data.get("data", []):
            citing = entry.get("citingPaper", {})
            year = citing.get("year")
            if year is not None:
                years.append(year)
        # The API reports the next page's offset, and omits it on the last page.
        # It sends no total, so never infer the end from one.
        if data.get("next") is None:
            break
        offset = data["next"]
        time.sleep(S2_DELAY)  # polite delay between pages
    return years


def fetch_citation_history(publications):
    """Fetch citation-year data for all publications, with incremental caching."""
    cache = {}
    if os.path.exists(S2_HISTORY_PATH):
        with open(S2_HISTORY_PATH) as f:
            cache = json.load(f)

    cached_papers = cache.get("papers", {})
    updated = 0

    for i, pub in enumerate(publications):
        paper_id = extract_paper_id(pub.get("url"))
        if not paper_id:
            continue

        current_count = pub.get("citationCount", 0)
        title = pub.get("title", "")
        key = _paper_key(title)
        cached = cached_papers.get(key, {})

        # Skip if the citation count hasn't changed, unless the saved history was
        # cut off at 100 citations (until Dec 2026 only the first page was read).
        by_year = cached.get("citations_by_year")
        truncated = current_count > 100 and sum((by_year or {}).values()) <= 100
        if cached.get("citationCount") == current_count and by_year is not None and not truncated:
            continue

        if i > 0 and updated > 0:
            time.sleep(S2_DELAY)

        print(f"    Fetching citations for: {title[:60]}...")
        try:
            years = fetch_citations_for_paper(paper_id)
        except Exception as e:
            print(f"      Error: {e}")
            continue

        # Build year histogram
        by_year = {}
        for y in years:
            by_year[str(y)] = by_year.get(str(y), 0) + 1

        cached_papers[key] = {
            "title": title,
            "citationCount": current_count,
            "citations_by_year": by_year,
        }
        updated += 1

    # Build aggregate histogram
    aggregate = {}
    for paper_data in cached_papers.values():
        for year, count in paper_data.get("citations_by_year", {}).items():
            aggregate[year] = aggregate.get(year, 0) + count

    result = {
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "aggregate": dict(sorted(aggregate.items())),
        "papers": cached_papers,
    }

    if _write_json_if_changed(S2_HISTORY_PATH, result):
        print(f"  Saved {S2_HISTORY_PATH} ({updated} papers updated)")
    else:
        print(f"  No substantive changes — {S2_HISTORY_PATH} unchanged.")

    # Print summary
    total = sum(aggregate.values())
    print(f"  Total citations tracked: {total}")
    for year in sorted(aggregate.keys()):
        print(f"    {year}: {aggregate[year]}")

    return result


# ---------------------------------------------------------------------------
# Google Scholar source (via `scholarly` library)
# ---------------------------------------------------------------------------
SCHOLAR_AUTHOR_ID = "1vkpStcAAAAJ"
# OpenAlex splits the author over two profiles, like Semantic Scholar.
OPENALEX_AUTHOR_IDS = ["A5079435585", "A5160310695"]
OPENALEX_WORKS_URL = "https://api.openalex.org/works"


def _normalize_title(title):
    """Normalize a title for deduplication: lowercase, strip trailing year,
    remove punctuation, collapse whitespace."""
    t = title.strip().lower()
    # Scholar sometimes appends the year to one of several duplicate records,
    # either bare ("Title, 2024") or parenthesised ("Title (2024)"). Strip both
    # so the variants normalise to one key and deduplicate against each other.
    t = re.sub(r'\s*\(\s*(?:19|20)\d{2}\s*\)\s*$', '', t)  # trailing "(YYYY)"
    t = re.sub(r'[,\s]+\d{4}\s*$', '', t)   # trailing ", YYYY"
    t = re.sub(r'[^a-z0-9\s]', '', t)         # punctuation
    return re.sub(r'\s+', ' ', t).strip()


def _paper_key(title):
    """Generate a short key for matching publications to citation history entries."""
    return _normalize_title(title).replace(' ', '_')[:60]


def _merge_manual_and_sort(publications):
    """Merge manual publications and sort by year (newest first), then citations."""
    manual = load_manual_publications()
    if manual:
        print(f"  Merging {len(manual)} manual publications.")
        # Same key as the page's dedupe (case, punctuation, trailing year), so a source's
        # slightly different spelling of the title does not list the paper twice.
        existing = {_paper_key(p["title"]) for p in publications}
        for m in manual:
            if _paper_key(m["title"]) not in existing:
                publications.append(m)
    publications.sort(key=lambda p: (-(p["year"] or 0), -p["citationCount"]))
    return publications


def _write_json_if_changed(path, data, volatile_keys=("fetched_at", "coherence")):
    """Write JSON to *path* only if the substantive content has changed.

    Strips *volatile_keys* (timestamps, coherence diffs) before comparing so
    that re-runs with identical citation data are true no-ops on disk.
    Returns True if the file was written, False if skipped.
    """
    def _strip(d):
        return {k: v for k, v in d.items() if k not in volatile_keys} if isinstance(d, dict) else d

    try:
        with open(path) as f:
            old = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        old = None

    if old is not None and _strip(old) == _strip(data):
        return False

    _write_json_atomic(path, data)
    return True


def _check_citation_coherence(citation_history, publications, prev_cache=None,
                              gap_abs_threshold=3, gap_rel_threshold=0.01):
    """Sanity-check that citation totals and the per-year history line up.

    Google Scholar's per-year chart only covers ~11 years, so the chart sum is
    typically *less than* the headline 'Cited by' total — that's expected.
    This check looks for *unexpected* inconsistencies and prints a warning
    section. It never raises.

    Side effect: writes a 'coherence' block back into ``citation_history``.

    Returns a list of (severity, message) tuples; severity is 'INFO', 'WARN',
    or 'ERROR'. ERROR means a logical impossibility (e.g. chart > total).
    """
    issues = []
    citedby = citation_history.get("citedby") or 0
    aggregate = citation_history.get("aggregate", {})
    papers = citation_history.get("papers", {})

    sum_aggregate = sum(aggregate.values())
    sum_paper_counts = sum(p.get("citationCount", 0) for p in publications)

    # 1. Hard invariant: chart sum cannot exceed total cited-by.
    if sum_aggregate > citedby and citedby > 0:
        issues.append((
            "ERROR",
            f"sum(aggregate)={sum_aggregate} > citedby={citedby} "
            f"(impossible — per-year chart cannot exceed total)"
        ))

    # 2. Soft invariant: the gap (older-than-chart citations) should be small
    #    and stable. A growing gap usually means newer years are under-counted.
    gap = citedby - sum_aggregate
    if citedby > 0 and prev_cache:
        prev_citedby = prev_cache.get("citedby") or 0
        prev_gap = prev_citedby - sum(prev_cache.get("aggregate", {}).values())
        delta_gap = gap - prev_gap
        if abs(delta_gap) >= gap_abs_threshold and abs(delta_gap) / max(citedby, 1) > gap_rel_threshold:
            issues.append((
                "WARN",
                f"chart-vs-total gap moved by {delta_gap:+d} since last run "
                f"(prev gap={prev_gap}, now={gap}). New citations may be "
                f"missing from recent-year bars; see if Scholar is logged in."
            ))

    # 3. Per-paper consistency: each paper's per-year sum should not exceed
    #    its own citationCount (the paper-level bar chart is bounded by its
    #    headline number).
    bad_papers = []
    for key, pd in papers.items():
        cby = pd.get("citationCount", 0)
        s = sum(pd.get("citations_by_year", {}).values())
        if s > cby:
            bad_papers.append((pd.get("title", key)[:60], s, cby))
    if bad_papers:
        issues.append((
            "WARN",
            f"{len(bad_papers)} paper(s) have per-year sum > citationCount "
            f"(first: '{bad_papers[0][0]}' sum={bad_papers[0][1]} "
            f"vs count={bad_papers[0][2]})"
        ))

    # 4. Informational deltas vs prior run.
    if prev_cache:
        prev_citedby = prev_cache.get("citedby") or 0
        prev_agg = prev_cache.get("aggregate", {})
        if prev_citedby and citedby and citedby != prev_citedby:
            issues.append((
                "INFO",
                f"citedby: {prev_citedby} -> {citedby} ({citedby - prev_citedby:+d})"
            ))
        for y in sorted(set(prev_agg) | set(aggregate)):
            old = prev_agg.get(y, 0)
            new = aggregate.get(y, 0)
            if old != new:
                issues.append(("INFO", f"  {y}: {old} -> {new} ({new - old:+d})"))

    # 5. Print a structured summary block.
    print("\nCoherence check:")
    print(f"  citedby (total):           {citedby}")
    print(f"  sum(aggregate per year):   {sum_aggregate}  (gap from total: {gap})")
    print(f"  sum(paper.citationCount):  {sum_paper_counts}")
    if not issues:
        print("  All invariants OK.")
    else:
        # Order: ERROR first, then WARN, then INFO.
        order = {"ERROR": 0, "WARN": 1, "INFO": 2}
        for sev, msg in sorted(issues, key=lambda i: order.get(i[0], 99)):
            print(f"  [{sev}] {msg}")

    citation_history["coherence"] = {
        "citedby": citedby,
        "sum_aggregate": sum_aggregate,
        "sum_paper_counts": sum_paper_counts,
        "gap_total_minus_aggregate": gap,
        "issues": [{"severity": s, "message": m} for s, m in issues],
    }
    return issues


def _setup_scholar_proxy(mode="auto"):
    """Set up scholarly's connection mode.

    Modes:
      'auto'        : ScraperAPI (if key set) -> direct (no proxy). On a fetch
                      failure, the caller may fall back to free proxies via
                      ``_enable_free_proxy_fallback``.
      'direct'      : no proxy.
      'scraperapi'  : require SCHOLARLY_SCRAPER_API_KEY env var; raises if missing.
      'free'        : free public proxies (often serve cached pages — discouraged).

    Returns the mode that was actually activated (one of 'direct', 'free',
    'scraperapi'). The returned value drives downstream throttling.
    """
    from scholarly import scholarly, ProxyGenerator

    api_key = os.environ.get("SCHOLARLY_SCRAPER_API_KEY")

    if mode == "direct":
        print("  Using direct connection (no proxy).")
        return "direct"

    if mode in ("scraperapi", "auto") and api_key:
        try:
            pg = ProxyGenerator()
            ok = pg.ScraperAPI(api_key)
            if ok:
                scholarly.use_proxy(pg)
                print("  Using ScraperAPI.")
                return "scraperapi"
        except Exception as e:
            print(f"  ScraperAPI setup failed: {e}")
        if mode == "scraperapi":
            raise RuntimeError("ScraperAPI key not provided or setup failed.")

    if mode == "free":
        try:
            pg = ProxyGenerator()
            pg.FreeProxies()
            scholarly.use_proxy(pg)
            print("  Using free proxy rotation (warning: may serve cached pages).")
            return "free"
        except Exception as e:
            print(f"  Free proxy setup failed ({e}); falling back to direct.")
            return "direct"

    # auto with no scraperapi key → start direct, only fall back to free on failure
    print("  Using direct connection (no proxy). Will fall back to free proxies if blocked.")
    return "direct"


def _enable_free_proxy_fallback():
    """Switch scholarly to free proxies after a direct attempt fails."""
    from scholarly import scholarly, ProxyGenerator
    try:
        pg = ProxyGenerator()
        pg.FreeProxies()
        scholarly.use_proxy(pg)
        print("  Switched to free proxy rotation as a fallback.")
        return True
    except Exception as e:
        print(f"  Could not start free proxy fallback: {e}")
        return False


def _pub_from_stub(stub):
    """Convert a Scholar profile-page entry into our publication shape.

    The profile page gives the title, year and citation count; authors, venue
    and links come from previously saved data (see _with_cached_pub_details).
    """
    bib = stub.get("bib", {})
    try:
        year = int(bib.get("pub_year"))
    except (ValueError, TypeError):
        year = None
    return {
        "title": bib.get("title", ""),
        "year": year,
        "venue": "",
        "citationCount": stub.get("num_citations") or 0,
        "url": "",
        "authors": [],
        "pdf": "",
    }


def _read_json_or_none(path):
    """Parse a JSON file, returning None if it is missing, unreadable or invalid."""
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _load_cached_papers(cache_path):
    """Return the per-paper entries (with history) from an existing cache file."""
    data = _read_json_or_none(cache_path)
    papers = data.get("papers") if isinstance(data, dict) else None
    if not isinstance(papers, dict):
        return {}
    return {
        k: v for k, v in papers.items()
        if isinstance(v, dict) and v.get("citations_by_year")
    }


# Publication fields that the Scholar profile page does not provide.
_PUB_DETAIL_FIELDS = ("authors", "venue", "url", "pdf", "arxiv")


def _load_cached_pub_details(pubs_path):
    """Map paper key -> previously saved publication entry."""
    data = _read_json_or_none(pubs_path)
    if not isinstance(data, list):
        return {}
    return {
        _paper_key(p["title"]): p
        for p in data
        if isinstance(p, dict) and p.get("title")
    }


def _with_cached_pub_details(pub, cached_pubs):
    """Fill a publication's empty detail fields from its previously saved entry.

    Without this, every Scholar run would strip all author lists, venues and
    links from the publication list, since the profile page lacks them.
    Fresh values always win; only empty fields are filled.
    """
    cached = cached_pubs.get(_paper_key(pub.get("title", "")))
    if not cached:
        return pub
    merged = dict(pub)
    for field in _PUB_DETAIL_FIELDS:
        if not merged.get(field) and cached.get(field):
            merged[field] = cached[field]
    if merged.get("year") is None and cached.get("year") is not None:
        merged["year"] = cached["year"]
    return merged


def _publications_regression(new_pubs, prev_pubs):
    """Return a reason string if any saved paper is missing from *new_pubs*.

    Papers do not normally disappear: a missing one means a partial response, a
    retitling or a corrected attribution, and each deserves a look.
    """
    new_keys = {_paper_key(p["title"]) for p in new_pubs}
    lost = [p["title"] for p in prev_pubs or [] if _paper_key(p["title"]) not in new_keys]
    if not lost:
        return None
    return f"{len(lost)} of {len(prev_pubs)} saved papers are missing:" + "".join(
        f"\n    - {title}" for title in lost
    )


def _history_regression(new_history, prev_history):
    """Return a reason string if *new_history* has much less data than before.

    Used as a last line of defence before overwriting the Scholar history:
    losing more than half the papers or half the aggregate citations in one
    run means the fetch went wrong, not that citations disappeared.
    """
    if not prev_history:
        return None

    def n_papers(h):
        return sum(1 for p in (h.get("papers") or {}).values() if p.get("citations_by_year"))

    def total(h):
        return sum((h.get("aggregate") or {}).values())

    prev_n, new_n = n_papers(prev_history), n_papers(new_history)
    if prev_n and new_n < prev_n / 2:
        return f"papers with history dropped from {prev_n} to {new_n}"
    prev_t, new_t = total(prev_history), total(new_history)
    if prev_t and new_t < prev_t / 2:
        return f"aggregate citations dropped from {prev_t} to {new_t}"
    return None


def _write_json_atomic(path, data):
    """Write JSON via a temp file + rename so readers never see a partial file."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _fetch_with_proxy_fallback(proxy_mode):
    """Fetch the author profile, falling back to free proxies on failure.

    The author profile contains the per-year citation chart that we use as the
    authoritative aggregate. We try the configured connection first, since
    free proxies often serve stale cached HTML that under-counts recent years.
    """
    from scholarly import scholarly

    def _do_fetch():
        author = scholarly.search_author_id(SCHOLAR_AUTHOR_ID)
        # "counts" parses the per-year chart from the same profile page (no extra
        # request); it is the aggregate used below, and the only per-year data
        # left when Google blocks the per-paper detail pages.
        return scholarly.fill(author, sections=["basics", "counts", "publications"])

    try:
        return _do_fetch()
    except Exception as e:
        # Only fall back to free proxies if we weren't already on a proxy.
        if proxy_mode not in ("auto", "direct"):
            raise
        print(f"  Direct fetch failed ({e}); enabling free-proxy fallback.")
        if not _enable_free_proxy_fallback():
            raise
        return _do_fetch()


def fetch_openalex_history():
    """Return {paper key: {year: citations}} for the author's works on OpenAlex."""
    history = {}
    for author_id in OPENALEX_AUTHOR_IDS:
        params = urllib.parse.urlencode({
            "filter": f"author.id:{author_id}",
            "select": "title,counts_by_year",
            "per-page": 200,
        })
        for work in _make_request(f"{OPENALEX_WORKS_URL}?{params}")["results"]:
            key = _paper_key(work.get("title") or "")
            by_year = {
                str(c["year"]): c["cited_by_count"]
                for c in work.get("counts_by_year") or [] if c["cited_by_count"]
            }
            # Versions of one paper share most citers: keep the larger, don't add.
            if key and sum(by_year.values()) > sum(history.get(key, {}).values()):
                history[key] = by_year
    return history


def _top_up_history(scholar_by_year, openalex_by_year, total):
    """Date the citations Scholar gained since its last per-paper history.

    Starts from Scholar's own (frozen) yearly counts and adds only the missing
    citations, newest year first, to years where OpenAlex has seen more. The
    result never drops below Scholar's history nor is topped up past *total*,
    Scholar's current count for the paper.
    """
    result = dict(scholar_by_year)
    missing = total - sum(result.values())
    for year in sorted(openalex_by_year, reverse=True):
        extra = min(missing, openalex_by_year[year] - result.get(year, 0))
        if extra > 0:
            result[year] = result.get(year, 0) + extra
            missing -= extra
    return dict(sorted(result.items()))


def _build_paper_histories(publications, prev_papers, openalex):
    """Per-paper history entries for the Scholar file.

    The inputs are stored next to the result ("scholar_by_year" as last fetched
    from Scholar, "openalex_by_year"), so every run recomputes from the original
    data and a failed OpenAlex request falls back to the saved copy.
    """
    papers = dict(prev_papers)  # papers no longer listed keep their history
    for pub in publications:
        key = _paper_key(pub["title"])
        prev = prev_papers.get(key, {})
        # Entries saved before OpenAlex was added hold Scholar's own counts.
        scholar = prev.get("scholar_by_year", prev.get("citations_by_year", {}))
        openalex_years = openalex.get(key) or prev.get("openalex_by_year", {})
        by_year = _top_up_history(scholar, openalex_years, pub["citationCount"])
        if by_year:
            papers[key] = {
                "title": pub["title"],
                "citationCount": pub["citationCount"],
                "citations_by_year": by_year,
                "scholar_by_year": scholar,
                "openalex_by_year": openalex_years,
            }
    return papers


def fetch_from_google_scholar(proxy_mode="auto"):
    """Fetch publications and citation history, using only Scholar's profile page.

    Google blocks scripts from the per-paper detail pages (since Dec 2026), so
    those are not requested: authors, venues and links come from saved data, and
    per-paper yearly counts are topped up from OpenAlex.
    """
    proxy_mode = _setup_scholar_proxy(proxy_mode)

    print("  Looking up Google Scholar profile...")
    author = _fetch_with_proxy_fallback(proxy_mode)

    raw_publications = [_pub_from_stub(stub) for stub in author.get("publications", [])]
    publications = _deduplicate_by_title(raw_publications)
    print(f"  Found {len(publications)} publications ({len(raw_publications)} before deduplication).")

    # Details: previously saved Scholar data first, then Semantic Scholar's,
    # which covers papers that are new to the profile.
    for path in (SCHOLAR_PUBS_PATH, S2_PUBS_PATH):
        cached = _load_cached_pub_details(path)
        publications = [_with_cached_pub_details(p, cached) for p in publications]
    publications = _merge_manual_and_sort(publications)

    print("  Fetching per-paper yearly citations from OpenAlex...")
    try:
        openalex = fetch_openalex_history()
        print(f"    Found {len(openalex)} cited papers.")
    except Exception as e:
        print(f"    Warning: OpenAlex request failed ({e}); using its saved data.")
        openalex = {}
    papers = _build_paper_histories(
        publications, _load_cached_papers(SCHOLAR_HISTORY_PATH), openalex
    )

    # The per-year chart on the profile is Scholar's own aggregate, already
    # deduplicated across papers. Fall back to summing papers if it is missing.
    cites_per_year = author.get("cites_per_year", {})
    if cites_per_year:
        aggregate = {str(y): c for y, c in sorted(cites_per_year.items())}
    else:
        aggregate = {}
        for paper in papers.values():
            for year, count in paper["citations_by_year"].items():
                aggregate[year] = aggregate.get(year, 0) + count
        aggregate = dict(sorted(aggregate.items()))

    return publications, {
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "source": "google_scholar",
        "citedby": author.get("citedby", 0),
        "aggregate": aggregate,
        "aggregate_source": "author_chart" if cites_per_year else "paper_sum",
        "papers": papers,
    }


# ---------------------------------------------------------------------------
# Publication list hygiene and presentation
#
# Mirrors chart.js (isNoisePublication / isSelfAuthor / formatAuthors /
# PUBLICATION_BADGES) so the server-rendered SEO list and the client-rendered
# list agree. tests/test_publication_render.py asserts the two stay in sync.
# ---------------------------------------------------------------------------

# Curated, independently verifiable recognitions only, keyed by _paper_key().
PUBLICATION_BADGES = {
    "unexpected_improvements_to_expected_improvement_for_bayesian": "NeurIPS 2023 Spotlight",
    "valley_saddlefree_quasinewton_search_for_gravitationalwave_d": "Learn2Design 2026 First Place",
}

_NOISE_PATTERNS = (
    re.compile(r"^\s*data\s+from\s*:", re.I),        # dataset deposit
    re.compile(r"supplementary\s+material", re.I),     # supplementary PDF
    re.compile(r"\.\s*(?:19|20)\d{2}\.\s"),           # "Authors. 2019. Title"
)


def is_noise_publication(title):
    """True for Scholar artifacts that dilute the publication list.

    Google Scholar attributes dataset deposits, supplementary-material PDFs and
    occasionally a mangled entry whose *title* is actually a citation string.
    They carry no citations and make the list look careless to exactly the
    audience that reads publication lists closely.
    """
    t = (title or "").strip()
    if not t:
        return True
    return any(p.search(t) for p in _NOISE_PATTERNS)


def filter_noise_publications(items):
    """Drop noise entries, preserving order."""
    return [p for p in items if not is_noise_publication(p.get("title", ""))]


def is_self_author(name):
    """True when an author string refers to the site owner.

    The same person is spelled several ways across sources ("Sebastian Ament",
    "Sebastian E Ament", "Sebastian Eduard Ament", "S Ament", "S. Ament"), so
    match on surname plus a first name starting with S.
    """
    parts = (name or "").strip().lower().replace(".", "").split()
    if len(parts) < 2:
        return False
    if parts[-1] != "ament":
        return False
    return parts[0].startswith("s")


# Papers whose first N authors contributed equally, keyed by _paper_key().
# Neither Scholar nor Semantic Scholar records this — it exists only as a
# footnote in the paper — so it is curated here. Keyed by POSITION, not name:
# the sources spell people differently ("Jihao Andreas Lin" vs "J. Lin"),
# whereas shared first authorship is always a prefix of the author list.
EQUAL_CONTRIBUTION = {
    "empirical_gaussian_processes": 2,
}


def equal_contribution_count(title):
    """How many leading authors share first authorship (0 if not applicable)."""
    return EQUAL_CONTRIBUTION.get(_paper_key(title or ""), 0)


def format_authors(authors, title=None):
    """Escaped author list with the site owner's name emphasised.

    Joint first authors are marked with an asterisk.
    """
    eq = equal_contribution_count(title) if title else 0
    out = []
    for i, a in enumerate(authors or []):
        name = html.escape(a)
        marked = (f'<strong class="author-self">{name}</strong>'
                  if is_self_author(a) else name)
        out.append(f'{marked}<sup class="author-eq">*</sup>' if i < eq else marked)
    return ", ".join(out)


def badge_for(title):
    """Badge text for a paper title, or '' when it has none."""
    return PUBLICATION_BADGES.get(_paper_key(title or ""), "")


def _safe_url(url):
    """Escape a URL and allow only http(s). Anything else renders as no link.

    Publication URLs originate from third-party APIs; without this a
    ``javascript:`` href would be written straight into the committed HTML.
    """
    u = (url or "").strip()
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        return ""
    return html.escape(u, quote=True)


def _render_html_seo():
    """Inject static publication HTML into index.html between SEO markers."""
    index_path = os.path.join(SCRIPT_DIR, "index.html")
    # Prefer Scholar data, fall back to S2
    pubs_path = SCHOLAR_PUBS_PATH if os.path.exists(SCHOLAR_PUBS_PATH) else S2_PUBS_PATH
    if not os.path.exists(pubs_path):
        print("No publications JSON found. Run the fetch first.")
        return

    with open(pubs_path) as f:
        pubs = json.load(f)

    # Drop Scholar noise before rendering so crawlers and JS-disabled visitors
    # see the same clean list the client-side renderer shows.
    pubs = _deduplicate_by_title(filter_noise_publications(pubs))

    # Generate static HTML for each publication.
    # Every interpolated field is escaped: titles, authors and URLs come from
    # third-party APIs and are never trusted.
    lines = []
    for pub in pubs:
        authors = format_authors(pub.get("authors", []), pub.get("title", ""))
        venue = f" &mdash; {html.escape(pub['venue'])}" if pub.get("venue") else ""
        title = html.escape(pub.get("title", ""))
        year = html.escape(str(pub.get("year") or "N/A"))
        citations = int(pub.get("citationCount", 0) or 0)
        link = _safe_url(pub.get("arxiv") or pub.get("url", ""))
        title_html = f'<a href="{link}">{title}</a>' if link else title
        badge = badge_for(pub.get("title", ""))
        badge_html = f' <span class="pub-badge">{html.escape(badge)}</span>' if badge else ""
        eq_note = (' &middot; <span class="pub-equal-note">* equal contribution</span>'
                   if equal_contribution_count(pub.get("title", "")) else "")
        lines.append(
            f'                <li class="publication"><strong>{title_html}</strong><br>'
            f'<span class="pub-authors">{authors}</span><br>'
            f'<span class="pub-meta">{year}{venue} &middot; {citations} citations'
            f'{badge_html}{eq_note}</span></li>'
        )

    seo_block = "\n".join(lines)

    with open(index_path) as f:
        page_html = f.read()

    # Replace between markers
    start_marker = "<!-- PUBLICATIONS_SEO -->"
    end_marker = "<!-- /PUBLICATIONS_SEO -->"
    start_idx = page_html.find(start_marker)
    end_idx = page_html.find(end_marker)
    if start_idx == -1 or end_idx == -1:
        print("SEO markers not found in index.html")
        return

    new_html = (
        page_html[: start_idx + len(start_marker)]
        + "\n"
        + seo_block
        + "\n                "
        + page_html[end_idx:]
    )

    with open(index_path, "w") as f:
        f.write(new_html)
    print(f"Injected {len(pubs)} publications into index.html for SEO")

    # Keep the citation numbers in llms.txt in step with the same data.
    from_scholar = pubs_path == SCHOLAR_PUBS_PATH
    citedby = 0
    if from_scholar:
        history = _read_json_or_none(SCHOLAR_HISTORY_PATH)
        if isinstance(history, dict):
            citedby = history.get("citedby") or 0
    # Scholar often lower-cases titles; prefer Semantic Scholar's casing.
    s2_pubs = _read_json_or_none(S2_PUBS_PATH)
    titles = {
        _paper_key(p["title"]): p["title"]
        for p in (s2_pubs if isinstance(s2_pubs, list) else [])
        if isinstance(p, dict) and p.get("title")
    }
    block = _render_llms_citations(
        pubs, citedby, "Google Scholar" if from_scholar else "Semantic Scholar", titles
    )
    if _replace_between_markers(LLMS_PATH, LLMS_START_MARKER, LLMS_END_MARKER, block):
        print("Updated citation numbers in llms.txt")


LLMS_PATH = os.path.join(SCRIPT_DIR, "llms.txt")
LLMS_START_MARKER = "<!-- CITATIONS: generated by update_publications.py --render-html; edits here are overwritten -->"
LLMS_END_MARKER = "<!-- /CITATIONS -->"


def _lower_bound(n, sig=2):
    """Floor *n* to *sig* significant digits (1332 -> 1300, 458 -> 450).

    Citations only grow, so a floored "N+" stays true until the next update.
    """
    n = int(n or 0)
    step = 10 ** max(len(str(n)) - sig, 0)
    return n // step * step


def _render_llms_citations(pubs, citedby, source, titles=None, top=3):
    """Markdown summary of publication and citation counts for llms.txt."""
    titles = titles or {}
    counts = [int(p.get("citationCount") or 0) for p in pubs]
    total = max(int(citedby or 0), sum(counts))
    n_pubs = len(pubs) // 10 * 10 if len(pubs) >= 10 else len(pubs)
    lines = [
        f"{n_pubs}+ publications, {_lower_bound(total):,}+ citations on {source}.",
        "",
        "Most cited:",
    ]
    ranked = sorted(pubs, key=lambda p: -int(p.get("citationCount") or 0))[:top]
    for p in ranked:
        title = titles.get(_paper_key(p.get("title", "")), p.get("title", ""))
        label = badge_for(p.get("title", "")) or ", ".join(
            str(x) for x in (p.get("venue"), p.get("year")) if x
        )
        label = f" ({label})" if label else ""
        cites = _lower_bound(p.get("citationCount"))
        lines.append(f'- "{title}"{label}: {cites:,}+ citations')
    return "\n".join(lines)


def _replace_between_markers(path, start_marker, end_marker, block):
    """Replace the text between two marker lines; return True if the file changed."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return False
    start = text.find(start_marker)
    end = text.find(end_marker)
    if start == -1 or end == -1 or end < start:
        print(f"Markers not found in {path}; left it unchanged.")
        return False
    new_text = text[: start + len(start_marker)] + "\n" + block + "\n" + text[end:]
    if new_text == text:
        return False
    with open(path, "w") as f:
        f.write(new_text)
    return True


def main():
    parser = argparse.ArgumentParser(description="Update publications and citation data.")
    parser.add_argument(
        "--source",
        choices=["s2", "scholar"],
        default="s2",
        help="Data source: 's2' for Semantic Scholar (default), 'scholar' for Google Scholar",
    )
    parser.add_argument(
        "--allow-shrink",
        action="store_true",
        help="Save the publication list even if papers disappeared from the source",
    )
    parser.add_argument(
        "--render-html",
        action="store_true",
        help="Inject static publication HTML into index.html for SEO",
    )
    parser.add_argument(
        "--scholar-proxy",
        choices=["auto", "direct", "free", "scraperapi"],
        default="auto",
        help=(
            "Connection mode for Google Scholar. 'auto' (default): direct, "
            "falling back to free proxies if blocked. 'direct': no proxy. "
            "'free': free public proxies (may serve stale cached pages — "
            "avoid if you can). 'scraperapi': requires SCHOLARLY_SCRAPER_API_KEY."
        ),
    )
    args = parser.parse_args()

    if args.render_html:
        _render_html_seo()
    elif args.source == "scholar":
        print("Fetching from Google Scholar...")

        prev_cache = _read_json_or_none(SCHOLAR_HISTORY_PATH)
        try:
            publications, citation_history = fetch_from_google_scholar(
                proxy_mode=args.scholar_proxy
            )
        except Exception as e:
            # Nothing has been written yet, so the saved files stay as they are.
            print(f"\n  Error: {e}")
            print("  Google Scholar update failed; saved files are unchanged.")
            sys.exit(1)

        if not args.allow_shrink:
            regression = _publications_regression(publications, _read_json_or_none(SCHOLAR_PUBS_PATH))
            if regression:
                print(f"\n  WARNING: not saving Scholar data: {regression}")
                print("  If they should be gone, re-run with --allow-shrink.")
                sys.exit(1)

        print(f"Total publications: {len(publications)}")

        # Coherence check (warns; never raises). Mutates citation_history to
        # include a 'coherence' block so the saved JSON records the audit.
        issues = _check_citation_coherence(citation_history, publications, prev_cache)

        pubs_written = _write_json_if_changed(SCHOLAR_PUBS_PATH, publications, volatile_keys=())
        regression = _history_regression(citation_history, prev_cache)
        if regression:
            print(f"\n  WARNING: not saving Scholar citation history: {regression}.")
            print("  The fetch likely failed; keeping the previous history file.")
            hist_written = False
        else:
            hist_written = _write_json_if_changed(SCHOLAR_HISTORY_PATH, citation_history)

        if pubs_written:
            print(f"Saved {SCHOLAR_PUBS_PATH}")
        if hist_written:
            print(f"Saved {SCHOLAR_HISTORY_PATH}")
        if not pubs_written and not hist_written:
            print("No substantive changes — Scholar files unchanged.")

        # Print summary
        total = citation_history.get("citedby") or sum(citation_history["aggregate"].values())
        print(f"\n{len(publications)} publications, {total} total citations:")
        for year in sorted(citation_history["aggregate"].keys()):
            print(f"    {year}: {citation_history['aggregate'][year]}")

        # Non-zero exit if a hard invariant was violated, but only after we've
        # written the (still-best-effort) data so the website isn't left empty.
        if any(sev == "ERROR" for sev, _ in issues):
            print("\n  WARNING: hard coherence invariant violated. Inspect output above.")
        if regression:
            sys.exit(1)
    else:
        main_s2(allow_shrink=args.allow_shrink)


def main_s2(allow_shrink=False):
    print("Fetching publications from Semantic Scholar...")
    papers = fetch_all_publications()

    print(f"Total papers fetched: {len(papers)}")
    papers = _deduplicate_by_title(papers)
    print(f"After deduplication: {len(papers)}")

    publications = process_publications(papers)

    if not allow_shrink:
        regression = _publications_regression(publications, _read_json_or_none(S2_PUBS_PATH))
        if regression:
            print(f"\n  WARNING: not saving Semantic Scholar data: {regression}")
            print("  If they should be gone, re-run with --allow-shrink.")
            sys.exit(1)  # make the weekly GitHub job fail visibly

    if _write_json_if_changed(S2_PUBS_PATH, publications, volatile_keys=()):
        print(f"Saved {S2_PUBS_PATH}")
    else:
        print(f"No substantive changes — {S2_PUBS_PATH} unchanged.")

    # Print summary
    print(f"\n{len(publications)} publications:")
    for pub in publications:
        print(f"  [{pub['year']}] {pub['title']} ({pub['citationCount']} citations)")

    # Fetch citation history
    print("\nFetching citation history...")
    fetch_citation_history(publications)


if __name__ == "__main__":
    main()
