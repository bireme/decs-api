#!/usr/bin/env python3
"""
Compare the old decsQuickTerm API with the new quickterm API.

Parses the XML from both endpoints and diffs the ordered list of
(tree_number, term) pairs. Standard library only, so it also runs inside the
app container (`make dev_diff_quickterm`).

A quickterm response is a top-2 "head" followed by the alphabetical "body";
the head repeats items that are also in the body. `--summary` reports the two
parts separately, one line per query, which is how the wildcard corpus is
scored (see .ai/plans/006-quickterm-wildcard-old-api-compatibility.md).

Usage:
    python scripts/diff_quickterm.py [--new-base URL] [--queries Q ...]
    python scripts/diff_quickterm.py --corpus wildcard --summary
    python scripts/diff_quickterm.py --new-base http://localhost:8000/api/thesaurus/quickterm/ \\
        --host-header decs-api.local

By default:
    Old API: https://srv.bvsalud.org/decsQuickTerm/search
    New API: https://decs-api.teste.bvsalud.org/api/thesaurus/quickterm/
"""

import argparse
import sys
import urllib.parse
import urllib.request
from difflib import unified_diff
from xml.etree import ElementTree

OLD_API = "https://srv.bvsalud.org/decsQuickTerm/search"
NEW_API_DEFAULT = "https://decs-api.teste.bvsalud.org/api/thesaurus/quickterm/"

# both servers sit behind an nginx that refuses non-browser clients
HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "pt-BR,pt;q=0.9,en;q=0.8",
    "upgrade-insecure-requests": "1",
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
}

CORPORA = {
    "default": [
        "sindrome respiratoria",  # canonical regression case (multi-word)
        # "coronavirus",             # single word, many hits
        # "dengue",                  # short, high-frequency term
        "insuficiencia cardiaca",  # multi-word, common
        "covid",  # acronym
        "doenca de cha*",  # wildcard at end
        "transtorno espectro au*",  # multiples words with wildcard
        "febre a*",  # wildcard head ranking (plan 006)
    ],
    # scored with --summary; baseline 2026-12-16: head 3/17, body 10/17
    "wildcard": [
        "febre a*",
        "febre am*",
        "febre af*",
        "febre ap*",
        "febre*",
        "virus da febre a*",
        "hepatite b*",
        "diabetes m*",
        "doenca de cha*",
        "sindrome respi*",
        "transtorno espectro au*",
        "insuficiencia card*",
        "dengue*",
        "malaria*",
        "tuberculose p*",
        "asma*",
        "cancer de ma*",
    ],
}

# summary mode compares whole bodies, so ask for every item
SUMMARY_COUNT = "1000"


def fetch_items(url, query, count=None, host_header=None, timeout=60):
    """Fetch XML from endpoint and return list of (id, term) tuples."""
    params = {"query": query}
    if count:
        params["count"] = count

    headers = dict(HEADERS)
    if host_header:
        headers["host"] = host_header

    request = urllib.request.Request(
        "%s?%s" % (url, urllib.parse.urlencode(params)), headers=headers
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        content = response.read()

    root = ElementTree.fromstring(content)
    return [(item.get("id", ""), item.get("term", "")) for item in root.iter("item")]


def format_items(items):
    """Format item list as numbered lines for diffing."""
    return [f"{i:4d}  {tree_id}  {term}" for i, (tree_id, term) in enumerate(items, 1)]


def print_full_diff(query, old_items, new_items):
    """Unified diff plus set differences for one query; True if identical."""
    print(f"\n{'=' * 72}")
    print(f"  Query: {query!r}")
    print(f"{'=' * 72}")

    old_lines = format_items(old_items)
    new_lines = format_items(new_items)
    identical = old_lines == new_lines

    if identical:
        print(f"  PASS — {len(old_items)} items, order matches exactly")
    else:
        print(f"  FAIL — old has {len(old_items)} items, new has {len(new_items)} items")
        print()
        for line in unified_diff(
            old_lines, new_lines, fromfile="old API", tofile="new API", lineterm=""
        ):
            print(f"  {line}")

    missing = set(old_items) - set(new_items)
    extra = set(new_items) - set(old_items)

    if missing:
        print(f"\n  Missing in new API ({len(missing)}):")
        for tree_id, term in sorted(missing):
            print(f"    - {tree_id}  {term}")

    if extra:
        print(f"\n  Extra in new API ({len(extra)}):")
        for tree_id, term in sorted(extra):
            print(f"    + {tree_id}  {term}")

    return identical


def main():
    parser = argparse.ArgumentParser(description="Diff old vs new quickterm API")
    parser.add_argument(
        "--new-base",
        default=NEW_API_DEFAULT,
        help="URL of the new quickterm endpoint (default: %(default)s)",
    )
    parser.add_argument(
        "--old-base",
        default=OLD_API,
        help="URL of the old quickterm endpoint (default: %(default)s)",
    )
    parser.add_argument(
        "--queries",
        nargs="*",
        default=None,
        help="Custom queries to test (overrides --corpus)",
    )
    parser.add_argument(
        "--corpus",
        choices=sorted(CORPORA),
        default="default",
        help="Built-in query list (default: %(default)s)",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="One line per query: head (top-2) and body (rest) OK/XX, plus totals",
    )
    parser.add_argument(
        "--count",
        default=None,
        help="count parameter sent to both APIs (--summary defaults to %s)" % SUMMARY_COUNT,
    )
    parser.add_argument(
        "--host-header",
        default=None,
        help="Host header for the new API only, e.g. a dev server's ALLOWED_HOSTS name",
    )
    args = parser.parse_args()

    queries = args.queries if args.queries else CORPORA[args.corpus]
    count = args.count or (SUMMARY_COUNT if args.summary else None)

    all_pass = True
    heads_ok = bodies_ok = 0

    for query in queries:
        try:
            old_items = fetch_items(args.old_base, query, count)
        except Exception as e:
            print(f"  [ERROR] Old API failed for {query!r}: {e}")
            all_pass = False
            continue

        try:
            new_items = fetch_items(args.new_base, query, count, args.host_header)
        except Exception as e:
            print(f"  [ERROR] New API failed for {query!r}: {e}")
            all_pass = False
            continue

        if args.summary:
            head_ok = old_items[:2] == new_items[:2]
            body_ok = old_items[2:] == new_items[2:]
            heads_ok += head_ok
            bodies_ok += body_ok
            all_pass = all_pass and head_ok and body_ok
            print(
                f"head={'OK' if head_ok else 'XX'} body={'OK' if body_ok else 'XX'} {query}"
                + ("" if head_ok else f"   old={[t for _, t in old_items[:2]]} new={[t for _, t in new_items[:2]]}")
            )
        else:
            all_pass = print_full_diff(query, old_items, new_items) and all_pass

    if args.summary:
        print(f"head {heads_ok}/{len(queries)}  body {bodies_ok}/{len(queries)}")
    else:
        print(f"\n{'=' * 72}")
        print("  ALL QUERIES PASSED" if all_pass else "  SOME QUERIES FAILED — see diff above")
        print(f"{'=' * 72}\n")

    sys.exit(0 if all_pass else 1)


if __name__ == "__main__":
    main()
