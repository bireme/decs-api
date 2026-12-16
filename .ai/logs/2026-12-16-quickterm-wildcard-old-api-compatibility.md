# Quickterm wildcard compatibility with the old API

- Spec: [features/002-quickterm-wildcard-old-api-compatibility.md](../features/002-quickterm-wildcard-old-api-compatibility.md)
- Plan: [plans/006-quickterm-wildcard-old-api-compatibility.md](../plans/006-quickterm-wildcard-old-api-compatibility.md)
- Branch: `feature/quickterm-wildcard-old-api-compatibility`

## Why

`scripts/diff_quickterm.py` for `febre a*`: the new quickterm returned the same 32 items as
`srv.bvsalud.org/decsQuickTerm`, but led with *Centro Pan-Americano de Febre Aftosa* where
the old API leads with *Febre Aparente, Febre Aftosa*. Probing found two more issues:
- `Febre A*` returned **0** items, because wildcard words were matched case-sensitively.
- An empty result reported `count="1000"`.

## Changes made

### 1. Case- and accent-insensitive wildcard words (`esearch_functions.py`)

- `fold_wildcard_word()` lowercases a word, then drops the combining marks of its NFKD form.
  That mirrors the `standard_asciifolding` analyzer, which ES does not apply to wildcard queries.
- `truncated_word_must(text, fold=False)` folds the wildcard words when `fold=True`.
- Only the `'quick'` branch passes `fold=True`. The wildcard `'103'` branch also serves
  `/term/` bool `103 x*`, so it is unchanged, as the spec scoped.

### 2. Wildcard top-2 ranked like the old API (`esearch_functions.py`)

- `rank_wildcard_head(hits, text)` reproduces Lucene classic scoring:
  1. `classic_length_norm()`: `1/sqrt(tokens)` quantized with Lucene `SmallFloat` 3.15
     (only when the query has a plain word);
  2. language `pt-br` / `es` / `en` / other;
  3. descriptor before qualifier;
  4. identifier;
  5. preferred term first;
  6. term id.

  Duplicates are dropped **before** the cut.
- `fetch_quick_hits()` is the new ES seam: one alphabetical search, which returns raw hits with
  `language_code`, `record_preferred_term` and `term_id`. `quick_items()` is the pure
  dedup/projection, now shared by both paths.
- `execute_quick_search()` loses `top_sorted`, which has no callers left.

### 3. One ES call for wildcard queries (`thesaurus_quickterm_api.py`)

- Wildcard queries call `fetch_quick_hits` once; the head and the alphabetical body both come
  from those hits. Plain queries keep their two calls (`103` relevance + alphabetical), unchanged.
- The unused `query0` is removed.

### 4. Per-request `count` (`thesaurus_quickterm_api.py`)

- `NoPaginator.get_limit()` computes `min(count, len(items))` from the request, returns every
  item for `count=0`, and raises a 400 for a negative `count`, as tastypie did. An explicit
  `limit` still defers to tastypie.
- The `self._meta.limit` writes are gone. That class-level state leaked between requests.

### 5. Tooling

- `scripts/diff_quickterm.py`:
  - fixed the syntax error (`"febre a*"",`);
  - ported to the standard library so it runs in the container;
  - added `--corpus wildcard` (17 queries), `--summary` (head/body OK per query plus totals),
    `--count`, `--old-base` and `--host-header`.
- `make dev_diff_quickterm DIFF_ARGS="…"` starts the working-tree server in the app container
  and diffs it against the old API. `DIFF_ARGS` goes through the environment, so quoted
  multi-word queries survive.

### 6. Tests

- New `api/tests/test_quick_ranking.py` covers the norm buckets, folding, and rankings for
  `febre a*`, `asma*` and `sindrome respi*` using real teste values, plus
  `quick_items`.
- `support.py` gets `raw_hit()` and a `FakeElasticsearch.fetch_quick_hits` seam
  (`quick_hits`, `fetch_calls`, `fetch_query()`).
- `test_regressions.py`:
  - The plan-001 locks (`QuickTermOrderingRegression`, the preferred/alphabetical sort clause)
    are replaced by `WildcardHeadRankingRegression`. Its docstring records that plan 006
    superseded them.
  - New: `CaseInsensitiveWildcardRegression`.
  - `WildcardMultiWordRegression` now targets the single search and still checks the `103`
    builder.
- `test_quickterm_endpoint.py`:
  - New `QuickTermWildcardTest`.
  - The count-leak characterization flips to `QuickTermPageSizeTest` (no leak, zero-hit
    `count="0"` / `meta.limit == 0`, `count=0`, negative `count` → 400).
  - The `$` test is retargeted.
- `test_query_building.py`: `quick` folds wildcard words; `103` does not; folding is off by
  default.
- `test_live.py`: pinned `febre a*` head, case equivalence, zero-hit count.

### 7. Docs

- `docs/quickterm-search.md`: query construction, the two flows, ranking key and page size are
  rewritten. They were already stale, describing the `103` full-field top-2 and
  `term_string.raw` sorting.
- `docs/quickterm-search-issues.md`: two resolved entries.

### 8. Review fixes

`/feature review` found that both deduplications were quadratic (`item not in items`) and that
`rank_wildcard_head` ran one over **every** hit just to keep 2. On a worst-case list of
10,000 mostly distinct hits that cost 1,658 ms for the head and 1,328 ms for the body.
- `quick_items()` dedups with a set of `(identifier, term_type, term_string)` keys: same
  output, linear time. The quadratic version predates this feature; it was fixed here at the
  user's request.
- `rank_wildcard_head()` dedups as it goes and stops at `size`.
- After the fixes: 7 ms each on 10k hits (23 ms for the head when the query has a plain word,
  which pays for the length norm). Responses are byte-identical to the pre-fix capture (56/56).
- `test_it_stops_once_the_head_is_full` locks the early stop.

## Verification (2026-12-16, local server = working tree, dev MySQL + teste ES)

| Check | Result |
| --- | --- |
| `make dev_test` | **192 tests OK** (15 live skipped). Baseline was 160 |
| `make dev_test_live` | **15 tests OK** |
| Wildcard corpus head vs old API | **14/17** (baseline 3/17; target ≥ 9). `febre a*` → Febre Aparente, Febre Aftosa |
| Wildcard corpus body | 10/17, unchanged (misses are French-term / tokenizer drift) |
| Previously matching heads | `febre ap*`, `doenca de cha*`, `transtorno espectro au*` still OK |
| Non-wildcard queries | `sindrome respiratoria`, `insuficiencia cardiaca`, `covid`, `febre`, `febre aftosa`, `musculos`: XML and JSON, default and `count=5`, **byte-identical** to the pre-change capture |
| Case | `Febre A*`, `FEBRE A*` ≡ `febre a*`, and `SINDROME RESPI*` ≡ `sindrome respi*` (all returned 0 items before) |
| Zero hits | `zzzxxq` → `count="0" total="0"` (was `count="1000"`) |
| Search-phase latency (`get_search`, median of 7) | wildcard **13–25 ms faster** (`febre a*` 48→34 ms, `fe*` 163→143 ms, `a*` 187→166 ms); plain query unchanged within noise |

`asma*` shows one more item than before. The old head held a single item, because ES returned pt
"Asma" and es "Asma" as its two hits and dedup collapsed them. The new head dedups before the
cut, as the old API does: *Asma, Asma Brônquica*. The body is unchanged.

Known head misses, not fixable with current data:
- `hepatite b*`: French terms, which the old index lacks.
- `febre*` and `cancer de ma*`: old index-order anomalies that no current field reproduces.

## Follow-ups

1. **Performance, N+1 in `dehydrate()`.** Each returned item runs its own `TreeNumbersList`
   query against MySQL. On teste, `febre*` spends ~55 ms in ES but ~296 ms end to end. This
   dominates autocomplete latency.
2. **Performance / correctness for huge prefixes.** The alphabetical search slices `s[0:total]`
   past `max_result_window` (10,000) for prefixes like `a*` (147,731 hits).
3. `/term/` wildcard builders (`words`, `1##` full_field, bool `103 x*`) are still
   case-sensitive, for the same reason the quickterm ones were (out of scope by decision).
4. A non-numeric `count` still raises a 500.
5. Envelope parity with the old API (old `count` echoes the request, `total` counts only the
   body) remains out of scope. Revisit if a client depends on it.
