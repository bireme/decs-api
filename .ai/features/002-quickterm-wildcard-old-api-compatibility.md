# 002 — Quickterm wildcard compatibility with the old API

## Goal

Make `/api/thesaurus/quickterm/` wildcard searches behave more like the old service
(`https://srv.bvsalud.org/decsQuickTerm/search`). Three small changes: wildcard words
become case-insensitive, the wildcard top-2 ("head") is ranked the way the old API
ranks it, and the per-request `count` no longer leaks between requests.

## Status

Specified, not started.

---

## Origin

`scripts/diff_quickterm.py` run on 2026-12-16 for `query=febre a*` (teste environment
`decs-api.teste.bvsalud.org` vs old `srv.bvsalud.org`):

```
FAIL — old has 32 items, new has 32 items
-   1  C01.925.256.700.363          Febre Aparente
+   1  SH1.010.020.030.040.050.070  Centro Pan-Americano de Febre Aftosa
```

Items 3–32 (the alphabetical body) match exactly. Only the head differs: the old head is
*Febre Aparente, Febre Aftosa*, the new head is *Centro Pan-Americano de Febre Aftosa,
Febre Aftosa*. More probing found the other divergences listed below.

> The script had a syntax error (`"febre a*"",` in `QUERIES`) and could not run. It
> was fixed in the working tree during this analysis. Commit that fix with this feature.

### Response anatomy (both APIs)

`items = head (top-2, op 103) + body (alphabetical, op 'quick', sorted on term_string.sort)`.
The head repeats items that also appear in the body. On the old API `Result/@total` is the
body count (30 for `febre a*`), so the old response holds `total + 2` items.

## Findings

| # | Divergence | Evidence | Decision |
| --- | --- | --- | --- |
| A | **Wildcard words are case-sensitive** | `Febre A*` / `FEBRE A*` → old 32 items, new **0**. `SINDROME RESPI*` → old 83, new **0**. ES `wildcard` queries skip the analyzer, so `A*` never matches the lowercased, ascii-folded token | **Fix** |
| B | **Wildcard head differs** | Head matches the old API on **3/17** wildcard probes (table below). New ranking ignores score: `record_preferred_term desc, term_string.sort asc` | **Fix (best effort)** |
| C | `Result` envelope semantics | Old: `count` echoes the requested count (default 100), `total` = body hits, `count` limits only the body (≤ count+2 items). New: `count` = items returned, `total` = head+body, `count` limits head+body | **Out of scope.** Envelope unchanged |
| D | **`count="1000"` on zero hits** | `get_search()` writes `self._meta.limit`, which is class-level and shared by every request. Zero hits → `limit = 0` → tastypie substitutes `max_limit` (1000). Concurrent requests can also read each other's limit | **Fix** (envelope meaning unchanged) |
| E | `lang` | Old ignores it (`febre aftosa&lang=en` returns PT terms). New filters (→ 0) | Out of scope |
| F | `$` | Old strips it (`febre am$` → 0). New treats it as `*` (→ 12) | Out of scope |
| G | Single-letter words | Old `febre a` ≡ `febre` (202 body). New ANDs token `a` (→ 4) | Out of scope |
| — | Body drift | French terms (`hepatite b*`), `COVID-19` hyphen tokens (`covid`), `Adult-Onset Diabetes Mellitus` | Data/tokenizer, not API |
| — | Non-wildcard head | `sindrome respiratoria`, `insuficiencia cardiaca`, `febre` heads differ | Out of scope (separate `match_phrase` branch) |
| — | Old accent bug | `síndrome resp*` → old 0, new 85 | New behaviour is better. Keep it |

### Head model inferred from the old API (B)

The old heads match **Lucene classic scoring**:

- Non-wildcard words are scored by field length (shorter term ranks higher). Lucene
  stores the norm in a single byte, so nearby lengths tie (3 and 4 tokens fall in the same bucket).
- Wildcard words get a constant score.
- Ties are broken by index (document) order.

| Query | Old head | Explanation |
| --- | --- | --- |
| `febre a*` | Febre Aparente, Febre Aftosa | Aparente / Aftosa / Amarela are 2-token ties → doc order |
| `febre am*` | Febre Amarela, Mosquito-da-Febre-Amarela | 2-token wins; the 3/4-token tie goes to doc order |
| `febre af*` | Febre Aftosa, Febre Suína Africana | 2 tokens, then 3 tokens beat the 6-token *Centro Pan-Americano…* |
| `febre*`, `malaria*`, `dengue*` | Febre Faringo Conjuntival…, Malária Hemolítica, Malária, Mosquito-da-Dengue, Dengue | Wildcard only → flat score → pure doc order |
| `diabetes m*`, `insuficiencia card*`, `hepatite b*` | pt preferred + synonym/es variant of one record | 2-token ties, same record adjacent in doc order |

An "anchored prefix first, then alphabetical" rule was tested and matched only **2/17**.
It is rejected.

### Wildcard corpus and baseline (2026-12-16, teste vs old, `count=1000`)

```
head=XX body=OK febre a*                head=XX body=OK sindrome respi*
head=XX body=OK febre am*               head=OK body=OK transtorno espectro au*
head=XX body=OK febre af*               head=XX body=OK insuficiencia card*
head=OK body=OK febre ap*               head=XX body=XX dengue*
head=XX body=OK febre*                  head=XX body=XX malaria*
head=XX body=OK virus da febre a*       head=XX body=XX tuberculose p*
head=XX body=XX hepatite b*             head=XX body=XX asma*
head=XX body=XX diabetes m*             head=XX body=XX cancer de ma*
head=OK body=OK doenca de cha*
head 3/17   body 10/17
```

Body misses are data drift and outside this feature.

---

## Requirements

### A — Case- and accent-insensitive wildcard words (quickterm only)

- Inside `truncated_word_must()` (`app/api/esearch_functions.py`), normalize every word
  that contains `*` the same way the `standard_asciifolding` analyzer would: lowercase,
  then ascii-fold (NFKD, drop combining marks). `Febre A*` → `febre a*`, `Síndr*` → `sindr*`.
- Leave non-wildcard words alone. They already go through `match`, which runs the analyzer.
- Scope is quickterm only: `truncated_word_must` serves only the `'quick'` and wildcard
  `'103'` branches. Do not change the `/term/` builders (`words`, `1##`), even though they
  have the same bug. Log that as a follow-up.
- Keep `$` → `*`.

### B — Wildcard top-2 ranked by score with a doc-order tiebreak

- Replace the `top_sorted` sort in `execute_quick_search` for wildcard queries. Rank by
  `_score desc` first, then a stable tiebreak that approximates the old document order.
- The score comes from the existing word-by-word query: `match` words carry BM25
  length normalization and `wildcard` words carry a constant score. Do not add
  a `scoring_boolean` rewrite. The old API does not reward rare expansions.
- BM25 does not quantize norms the way classic Lucene does. If raw BM25 separates ties the
  old API makes (3 vs 4 tokens), the plan may reproduce the buckets, for example with a
  `function_score` / script on token count. It must justify this against the corpus.
- Tiebreak: **use existing fields first.** Evaluate on dev data, in order:
  `_doc`, `identifier_concept.identifier.pk`, `identifier_concept.pk`, combined with
  `record_preferred_term` / `language_code`. A new indexed sort-key field that requires a
  rebuild is allowed **only if** no existing field reaches the acceptance bar. If one is
  needed, the spec's deploy notes must list `make dev_search_index_build` and the prod reindex.
- The non-wildcard `'103'` branch (`match_phrase` + boosts) stays as it is.

### D — No shared `count` state

- Stop writing `self._meta.limit` in `QuickTermResource.get_search`. Compute the limit
  per request, for example in `NoPaginator`/`get_list`, so concurrent requests stay isolated.
- Keep today's envelope meaning: `count` = items returned, `total` = head+body,
  `count` caps head+body. The only change: a zero-hit response reports `count="0"`
  instead of `"1000"` (XML `Result/@count` and JSON `meta.limit` both).

### Tooling

- `scripts/diff_quickterm.py`: commit the syntax fix. Add the 17-query wildcard corpus
  above as a named set and a summary mode that prints `head`/`body` OK per query plus
  totals (as above), so the acceptance bar can be checked repeatedly.
- Add a `make` target for it (AGENTS.md: use make), for example `make diff_quickterm
  NEW_BASE=…`.

## Acceptance criteria

1. `Febre A*`, `FEBRE A*`, `febre A*` return the same items as `febre a*`.
   `SINDROME RESPI*` returns the same items as `sindrome respi*`.
2. `febre a*` head = **Febre Aparente, Febre Aftosa**: exact match with the old API.
3. The 3 heads that match today still match: `febre ap*`, `doenca de cha*`,
   `transtorno espectro au*`.
4. Head matches **≥ 9/17** on the wildcard corpus. Body matches stay at **10/17** (no
   body regression).
5. Non-wildcard queries are unchanged: `sindrome respiratoria`, `insuficiencia cardiaca`
   and `covid` produce the same output before and after.
6. A zero-hit query (`zzzxxq`) returns `count="0" total="0"`. Two sequential requests with
   different result sizes report their own counts.
7. `make dev_test` passes offline. New and updated tests:
   - Unit: `truncated_word_must` lowercases and folds wildcard words and leaves plain
     words untouched. The wildcard `'103'` and `'quick'` DSL contain the normalized
     pattern.
   - Unit: the wildcard top-2 search sorts on `_score` first, then the chosen tiebreak.
   - The plan-001 lock `QuickSearchSortClauseRegression.test_the_top_two_are_ordered_preferred_first_then_alphabetically`
     is **replaced, not deleted silently**. Its docstring records that plan 002 of the
     features dir superseded the preferred/alphabetical tiebreak.
   - Endpoint: the zero-hit `count` and the absence of cross-request leakage.
   - Live layer (`DECS_TEST_ES=1`): pinned head for `febre a*` and the case-insensitive
     equivalence.
8. `make dev_test_live` passes. The corpus diff run against the dev/teste stack meets 2–4.
9. `docs/quickterm-search-issues.md` gains an entry for case-insensitive wildcards and the
   head ranking. Implementation log in `.ai/logs/`.

## Out of scope

- The `Result` envelope semantics (C): `count` echo, `total` = body, body-only truncation.
- `lang` (E), `$` stripping (F), single-letter / stopword handling (G).
- Non-wildcard head ranking.
- Wildcard case-folding on `/api/thesaurus/term/` (`words`, `101–107`).
- Body drift (French terms, `COVID-19` tokenization).
- Response cosmetics: `version="0.1.0"`, ISO-8859-1 encoding, pretty-printing.

## Follow-ups to log

1. `/term/` wildcard builders (`words`, `1##` full_field) are case-sensitive for the same reason as A.
2. `count` is not validated: `int(count)` on a non-numeric value raises a 500.
3. Envelope parity (C) if a client turns out to depend on it.

## Risks

- **Doc-order proxy.** The old index order comes from the old ISIS/Lucene build. No
  existing field may track it well enough. Mitigation: measure on dev data before
  committing to a field. The reindex fallback needs separate approval at deploy time.
- **Local ES is empty.** On 2026-12-16 the dev `esdata` volume had no thesaurus indices
  (red cluster, unassigned system shards). Planning needs `make dev_search_index_build`
  against the dev DB, or teste access, before the tiebreak can be evaluated.
- **Old API drift.** The corpus baseline depends on a live third-party service. Record the
  run date with every measurement.
