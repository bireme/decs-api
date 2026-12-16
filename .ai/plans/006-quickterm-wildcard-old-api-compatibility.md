# 006 — Quickterm wildcard compatibility with the old API

Spec: `.ai/features/002-quickterm-wildcard-old-api-compatibility.md`
Approved 2026-12-16.

## Context

`scripts/diff_quickterm.py` for `febre a*` shows that the new quickterm returns the same 32
items as `srv.bvsalud.org/decsQuickTerm`, but the top-2 head differs: old *Febre Aparente,
Febre Aftosa*, new *Centro Pan-Americano de Febre Aftosa, Febre Aftosa*. Probing found three
fixable gaps:

1. **Wildcard words are case-sensitive.** `Febre A*` → 0 items, while the old API returns 32.
2. **Wildcard head ranking.** The new head is sorted preferred-first, then alphabetically,
   and matches the old head on 3/17 corpus queries.
3. **`count` leaks between requests.** It is written into class-level `_meta.limit`, so a
   zero-hit query reports `count="1000"`.

The endpoint serves an **ajax autocomplete**, so latency matters.

### What the prototype established (teste Elasticsearch, 2026-12-16)

The old head follows **Lucene classic scoring**:
- Plain words are scored by length norm `1/sqrt(tokens)`, quantized to one byte
  (SmallFloat 3.15). That gives 1 tok → 1.0, 2 → 0.625, 3–4 → 0.5, …
- Wildcard words score a flat constant.
- Ties break on index order, which approximates to: Portuguese first, then descriptor id,
  then preferred term first.
- Identical terms are deduplicated **before** the top 2 are taken (for example, `asma*` →
  *Asma, Asma Brônquica*).

| Ranking key (all with dedup) | Head matches |
| --- | --- |
| today: preferred desc, `term_string.sort` | 3/17 |
| BM25 `_score`, lang, ident, pref | 12/17 |
| **quantized norm (only if the query has a plain word), lang, ident, pref, term id** | **14/17** |

The three remaining misses are not fixable here: `hepatite b*` is French-term drift, and
`febre*` / `cancer de ma*` are old index-order anomalies. Acceptance needs ≥ 9/17 →
**met with existing fields, no reindex.**

For wildcard queries the top-2 query and the alphabetical query are **identical**: same
`truncated_word_must`, same `must_not` and same filters. Measured latencies:

| query | hits | head today | head over all hits | body today |
| --- | ---: | ---: | ---: | ---: |
| `febre a*` | 30 | 35 ms | 39 ms | 24 ms |
| `fe*` | 6,362 | 23 ms | 230 ms | 239 ms |
| `a*` | 147,731 | 46 ms | 264 ms | 469 ms |

Python ranking over 10k hits costs 7 ms with no plain word and 26 ms with one.
**Decision (user): use a single ES call for wildcard queries.** The head is ranked in
Python from the body's hits, so each request saves one ES round trip (~20–45 ms).
Non-wildcard queries keep their two calls unchanged.

## Approach

### 1. `app/api/esearch_functions.py`

- **`fold_wildcard_word(word)`**: lowercase, then NFKD-decompose and drop combining marks.
  This mirrors the `standard_asciifolding` analyzer for words that skip analysis.
- **`truncated_word_must(text, fold=False)`**: when `fold=True`, wildcard words go
  through `fold_wildcard_word`. Plain words stay unchanged, because `match` already
  analyzes them.
  - Only the `'quick'` branch passes `fold=True`.
  - The wildcard `'103'` branch is also reachable from `/term/` bool `103 x*`, so it
    stays unfolded. That keeps `/term/` unchanged, per the spec.
- **`fetch_quick_hits(simple_search)`**: this becomes the new ES seam. It runs the body search
  as `execute_quick_search(sort='Y')` does today (`term_string.sort asc`, every hit) and
  returns one raw dict per hit in that order: `identifier`, `term_type`, `term_string`,
  `language_code`, `record_preferred_term`, `term_id` (`hit.meta.id`, as int).
- **`quick_items(hits)`**: pure function. It projects hits to
  `{identifier, term_type, term_string}` and dedups in order, which is today's body logic.
- **`classic_length_norm(term_string)`**: pure function. It counts tokens with `\w+`
  (an approximation of the standard tokenizer; it splits on hyphens) and returns
  `byte315_to_float(float_to_byte315(1/sqrt(n)))` (Lucene SmallFloat, via `struct`).
- **`rank_wildcard_head(hits, text, size=2)`**: pure function.
  - Sort key: `(-classic_length_norm(term) if text has a non-wildcard word else 0,
    LANG_RANK[language_code] (pt-br 0, es 1, en 2, other 3), term_type (descriptor 0,
    qualifier 1), identifier, record_preferred_term != 'Y', term_id)`.
  - Dedup on `(identifier, term_type, term_string)`, take `size`, and return items in
    the `quick_items` shape.
- **`execute_quick_search(simple_search, sort=None)`**: drop `top_sorted`, which no longer
  has callers. Implement the `sort='Y'` path as `quick_items(fetch_quick_hits(...))`, so
  body behaviour has a single source. The `sort=None` path (non-wildcard relevance,
  size=2) is unchanged.

### 2. `app/api/thesaurus_quickterm_api.py`

- `get_search`, wildcard path (`'*' in query` after `$`→`*`): build
  `get_search_q('quick', …)`, then
  `hits = fetch_quick_hits(quick_search)` and
  `items = rank_wildcard_head(hits, query) + quick_items(hits)`.
  There is no `'103'` call.
- Non-wildcard path: unchanged (`'103'` relevance plus `'quick'` with `sort='Y'`).
- Remove the `self._meta.limit` writes (lines 128–131).
- **`NoPaginator.get_limit()`**: if the request has `limit`, defer to `super()`.
  Otherwise use `int(request_data.get('count', '100'))` and return `min(count, len(objects))`,
  or `len(objects)` when `count` is 0 (today's "all items" behaviour). Zero hits → 0 →
  `count="0"`. A non-numeric `count` still raises a 500, as today (spec follow-up).
- Delete the unused `query0` variable.

### 3. `scripts/diff_quickterm.py` and `Makefile`

- Keep the syntax fix (already in the working tree).
- Port the script to `urllib` + `xml.etree`, as `parity_check.py` does, because `requests`
  is not a project dependency and the script must run in the app container.
- Add the 17-query wildcard corpus (`--corpus wildcard`) and a `--summary` mode that prints
  `head=OK|XX body=OK|XX query` lines plus `head n/17  body n/17`.
- Add `--host-header` (the dev `ALLOWED_HOSTS` needs it).
- `make dev_diff_quickterm DIFF_ARGS="…"`: start `runserver` in the container, as
  `dev_test_live` does (`DJANGO_ALLOWED_HOSTS=localhost`, `scripts/wait_for_api.py`),
  then run the script against `http://localhost:8000/api/thesaurus/quickterm/`.

### 4. Tests (`app/api/tests/`)

- **`support.py`**:
  - Add `raw_hit(record, term_string=None, term_type='descriptor', language_code='pt-br',
    preferred='Y', term_id=…)`.
  - Add `FakeElasticsearch.fetch_quick_hits(search_q)`, which records calls in
    `fetch_calls` and returns `quick_hits` (default `[]`), plus `fetch_query(i)`.
  - Patch `api.thesaurus_quickterm_api.fetch_quick_hits`. Remove `top_sorted` from the
    fake `execute_quick_search`.
- **`test_query_building.py`**:
  - `truncated_word_must(…, fold=True)` folds `Febre`/`Síndr*`/`A*` wildcard words and
    leaves plain words alone. The default stays unfolded.
  - The `'quick'` DSL for `Febre A*` contains `{'wildcard': {'term_string': 'a*'}}`.
  - The wildcard `'103'` DSL is unchanged.
- **New `test_quick_ranking.py`** (`SimpleTestCase`, real values from teste):
  - `classic_length_norm` buckets: 1→1.0, 2→0.625, 3→0.5, 4→0.5, 6→0.375.
  - `febre a*`: Aparente (ident 6977, N), Aftosa (7244, Y), Amarela (16325, Y),
    Mosquito-da-Febre-Amarela (2263, N, 4 tok) and Centro Pan-Americano… (29445, Y, 6 tok)
    rank to **Febre Aparente, Febre Aftosa**.
  - `asma*` (wildcard only, so no norm): the es "Asma" duplicate is skipped and en
    "Asmanex" (ident 291) loses to Portuguese → **Asma, Asma Brônquica**.
  - `sindrome respi*`: within ident 13549 the preferred term comes first → **Síndrome do…,
    Síndrome de…**, ahead of Bovina (ident 24494).
  - A single hit gives a one-item head. Qualifiers rank after descriptors on ties.
- **`test_regressions.py`**:
  - Replace `QuickTermOrderingRegression` and the two plan-001 sort-clause tests with
    `WildcardHeadRankingRegression`. Its docstring says the plan-001 preferred/alphabetical
    tiebreak was superseded by plan 006.
    - A wildcard query makes **one** `fetch_quick_hits` call and **no**
      `execute_quick_search` call, and its head comes from `rank_wildcard_head`.
    - A plain query still makes two `execute_quick_search` calls.
  - Keep the alphabetical-sort clause test, retargeted to `fetch_quick_hits`.
  - Retarget `WildcardMultiWordRegression` to the single fetch: word-by-word, no
    `full_field` wildcard.
  - Add a `CaseInsensitiveWildcardRegression`.
- **`test_quickterm_endpoint.py`**:
  - Retarget the `$` test to `fetch_query(0)`.
  - Flip `test_the_page_size_of_one_request_leaks_into_the_next` into a positive test: no
    leak, and a zero-hit request reports `count="0"` (XML) / `meta.limit == 0` (JSON).
  - Add an end-to-end wildcard test: raw hits → rendered head followed by the
    alphabetical body.
- **`test_live.py`**:
  - `febre a*` head is `['Febre Aparente', 'Febre Aftosa']`.
  - `Febre A*` and `FEBRE A*` return the same items as `febre a*`.
  - `zzzxxq` gives `count="0"`.

### 5. Docs and bookkeeping

- `docs/quickterm-search.md`: document the single-call wildcard flow and the head ranking key.
- `docs/quickterm-search-issues.md`: add entries for case-insensitive wildcards and head
  ranking, with the 14/17 result and the known misses.
- Log performance follow-ups in the implementation log:
  - `dehydrate()` makes one `TreeNumbersList` query per item (N+1). `febre*` spends
    ~55 ms in ES but 296 ms end to end.
  - The body uses `s[0:total]` beyond `max_result_window` for huge prefixes like `a*`.
- Write the implementation log to `.ai/logs/2026-12-16-quickterm-wildcard-old-api-compatibility.md`.

## Critical files

`app/api/esearch_functions.py`, `app/api/thesaurus_quickterm_api.py`,
`app/api/tests/{support,test_regressions,test_quickterm_endpoint,test_query_building,test_live}.py`,
new `app/api/tests/test_quick_ranking.py`, `scripts/diff_quickterm.py`, `Makefile`,
`docs/quickterm-search*.md`.

## Verification

1. `make dev_test`: the offline suite passes, including the new ranking unit tests.
2. `make dev_test_live`: the live layer passes against dev MySQL + teste ES (pinned
   `febre a*` head, case equivalence, zero-hit count).
3. `make dev_diff_quickterm DIFF_ARGS="--corpus wildcard --summary"`:
   - head ≥ 9/17 (expect 14/17)
   - body 10/17 (no regression)
   - `febre ap*`, `doenca de cha*`, `transtorno espectro au*` still OK
4. `make dev_diff_quickterm DIFF_ARGS="--queries 'sindrome respiratoria' 'insuficiencia cardiaca' covid"`:
   output identical before and after the change. Capture the "before" run on `main` first.
5. Latency spot-check against the local server: `febre a*`, `fe*` and `a*` are no slower
   than the teste API's current end-to-end times.
6. `Febre A*`, `FEBRE A*`: same items as `febre a*`. `zzzxxq` → `count="0" total="0"`.
