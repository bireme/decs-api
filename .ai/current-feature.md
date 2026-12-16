# Current Feature: Quickterm wildcard compatibility with the old API

## Status

<!-- Not Started|In Progress|Completed -->

In Progress

## Goals

<!-- Goals & requirements -->

- Wildcard words in quickterm are case- and accent-insensitive: `Febre A*`, `FEBRE A*` and
  `febre A*` return the same items as `febre a*`, and `SINDROME RESPI*` matches
  `sindrome respi*`.
- `febre a*` top-2 matches the old API exactly: **Febre Aparente, Febre Aftosa**.
- The wildcard top-2 is ranked in Python from a single ES call: quantized Lucene-classic
  length norm (only when the query has a plain word), then pt-br/es/en/other, descriptor
  id, preferred first, term id, with dedup before the cut. On the 17-query
  wildcard corpus the head matches **≥ 9/17** (baseline 3/17). The 3 current matches
  still match (`febre ap*`, `doenca de cha*`, `transtorno espectro au*`).
- No body regression (body stays at 10/17), and non-wildcard queries are unchanged
  (`sindrome respiratoria`, `insuficiencia cardiaca`, `covid`).
- A zero-hit query reports `count="0"` instead of `"1000"`. The limit is computed per
  request and no longer leaks through `self._meta.limit`.
- `make dev_test` passes offline with new and updated unit, endpoint and live tests.
  The plan-001 sort lock is replaced with a documented reason. `make dev_test_live`
  passes.
- `scripts/diff_quickterm.py` has the corpus plus a head/body summary mode, run via a
  `make` target.

## Notes

<!-- Any extra notes -->

Full specification: [`features/002-quickterm-wildcard-old-api-compatibility.md`](features/002-quickterm-wildcard-old-api-compatibility.md)

**Origin:** `diff_quickterm.py` for `febre a*` (2026-12-16). Same 32 items and the
alphabetical body is identical; only the top-2 differs (old: Febre Aparente / Febre
Aftosa, new: Centro Pan-Americano de Febre Aftosa / Febre Aftosa).

**Key decisions**

| Branch | Decision |
| --- | --- |
| Wildcard normalization | Lowercase + asciifold wildcard words in Python, inside `truncated_word_must` |
| Fix reach | Quickterm `quick` branch only; the wildcard `103` branch stays unfolded because `/term/` bool `103 x*` uses it; `/term/` builders untouched |
| Top-2 rule | Lucene-classic quantized length norm + doc-order proxy (lang, descriptor id, preferred, term id), ranked in Python; prototype 14/17 |
| ES calls | Wildcard: one call (head + body from the same hits); non-wildcard unchanged (two calls) |
| Tiebreak field | Existing fields only (no reindex needed) |
| Acceptance | `febre a*` exact + no regressions + ≥ 9/17 head matches |
| Result envelope | **Unchanged** (old `count`/`total` semantics out of scope) |
| Count leak | Fixed; keeps today's meaning, zero hits → `count="0"` |

**Out of scope:** envelope semantics, `lang`, `$` stripping, single-letter words,
non-wildcard head, `/term/` wildcard case, body drift (French terms, `COVID-19`
tokens), response cosmetics (version, encoding).

**Risks**

- The doc-order proxy may not track the old ISIS/Lucene index order.
- The local dev ES had no thesaurus indices on 2026-12-16. Run `make dev_search_index_build`
  (or use teste) before evaluating the tiebreak.
- The baseline depends on the live old API. Date every measurement.

**Script fix:** the syntax error in `scripts/diff_quickterm.py` (`"febre a*"",`) is fixed on this branch.

Per AGENTS.md: use `make` commands throughout, and write an implementation log to
`.ai/logs/` when done.

## Detailed Plan

<!-- Link to detailed plan file -->

[006-quickterm-wildcard-old-api-compatibility.md](plans/006-quickterm-wildcard-old-api-compatibility.md)

## History

<!-- Keep this updated. Earliest to latest -->

- `.ai/plans/001-fix-ordering-terms-quickterm.md` — fix ordering of terms in quickterm
- `.ai/plans/002-fix-wildcard-multiword-quickterm.md` — fix multi-word wildcard (`*`) search
- 2026-08-10: Starting Upgrade to Django 5.2 LTS, Python 3.14, current libraries, and uv — following plan [003-upgrade-django-52-python-314.md](plans/003-upgrade-django-52-python-314.md)
- 2026-08-12: Starting API endpoint test suite — following spec [001-api-endpoint-test-suite.md](features/001-api-endpoint-test-suite.md)
- 2026-08-12: Starting API endpoint test suite — following plan [004-api-endpoint-test-suite.md](plans/004-api-endpoint-test-suite.md)
- 2026-08-12: Implemented API endpoint test suite on branch `feature/api-endpoint-test-suite` — log [logs/2026-08-12-api-endpoint-test-suite.md](logs/2026-08-12-api-endpoint-test-suite.md)
- 2026-12-16: Starting Quickterm wildcard compatibility with the old API — following plan [006-quickterm-wildcard-old-api-compatibility.md](plans/006-quickterm-wildcard-old-api-compatibility.md)
- 2026-12-16: Implemented Quickterm wildcard compatibility with the old API on branch `feature/quickterm-wildcard-old-api-compatibility` — log [logs/2026-12-16-quickterm-wildcard-old-api-compatibility.md](logs/2026-12-16-quickterm-wildcard-old-api-compatibility.md)
