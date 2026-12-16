# Quick Term Search (Elasticsearch)

## Overview
The quick term endpoint (`/api/thesaurus/quickterm/`) returns preferred terms and synonyms from DeCS/MeSH using Elasticsearch. It combines a small "exact" result set with a broader, alphabetically sorted set and outputs a compact XML or JSON payload.

Key modules:
- `app/api/thesaurus_quickterm_api.py` — resource, request parsing, result assembly.
- `app/api/esearch_functions.py` — Elasticsearch DSL query builders and executors.
- `app/api/ws_decs_serializer.py` — XML shaping for quick search responses.

## Request Parameters
- `query` (required): search text. `$` is converted to `*`. `*` enables wildcard.
- `lang` (optional): language code (validated via `get_valid_lang`). When omitted, results exclude Spanish `es-es` via `must_not`.
- `ths` (default `1`): thesaurus id.
- `status` (default `1`): term status filter.
- `count` (default `100`): max items returned (top 2 and alphabetical list together); `0` returns every item.

Example:
- `GET /api/thesaurus/quickterm/?query=acute%20abdom*&lang=en&count=25`

## Indices and Fields
Search runs against:
- `descriptor_term` and `qualifier_term` indices.
Important fields used:
- `term_string` (text/keyword, supports `.raw`).
- `term_string__full_field` (exact/full-field matching).
- `language_code`, `status`, `term_thesaurus` for filtering.

## Query Construction
Implemented in `get_search_q(op_prefix='quick', ...)`:
- Plain text: word-level match with AND semantics, `Q('match', term_string={"query": text, "operator": "AND"})`.
- Wildcard (`*` present): word by word (`truncated_word_must(text, fold=True)`). Each word is an AND-ed
  `must`; a word with `*` becomes `Q('wildcard', term_string=...)`, the others `Q('match', term_string=word)`.
  This matches non-contiguous words (`transtorno espectro au*` → "Transtorno **do** Espectro Autista").
- Wildcard words are lowercased and ascii-folded (`fold_wildcard_word`) before the search. A wildcard query
  is not analyzed, so without this `Febre A*` would not match the lowercased, folded tokens of `term_string`.
  Plain words need nothing, because `match` runs the analyzer.
- Filters: `status`, optional `language_code`, and `term_thesaurus` are applied via `filter`.
- When `lang` is omitted, a `must_not Q('match', language_code="es-es")` excludes Spanish from Spain.

A response is a **top 2** ("head") followed by the **alphabetical list** ("body"). A term can appear in
both, as in the old API.

### Plain query: two searches
1) Top 2 by relevance, prefix `103` (`execute_quick_search(exact_search)`, `size=2`): `match_phrase`
   (slop 1) on `term_string`, boosted by `match_phrase_prefix` and an exact `term_string.raw` match.
2) Alphabetical list (`execute_quick_search(quick_search, 'Y')`): the `quick` query sorted by
   `term_string.sort` ascending. That keyword has no normalizer, so it gives the old API's byte order.

### Wildcard query: one search
For a truncated query the top 2 and the alphabetical list match the same terms. The resource searches
once (`fetch_quick_hits`, sorted by `term_string.sort`) and builds both from those hits:
- body: `quick_items(hits)`, in alphabetical order without duplicates;
- head: `rank_wildcard_head(hits, query)`, which reproduces the old API's Lucene classic ranking.
  The sort key is:
  1. the length norm `1/sqrt(tokens)`, quantized to one byte as Lucene stored it (1 token → 1.0,
     2 → 0.625, 3–4 → 0.5, …). This applies **only when the query has a plain word**, because a
     wildcard word scores flat in the old API;
  2. language: `pt-br`, `es`, `en`, then any other;
  3. descriptors before qualifiers;
  4. descriptor/qualifier identifier (a proxy for the old index order);
  5. the preferred term before its synonyms;
  6. term id.

  Duplicates are removed **before** the top 2 are taken.

Against `srv.bvsalud.org/decsQuickTerm` this matches the head of 14 of 17 corpus queries
(`make dev_diff_quickterm DIFF_ARGS="--corpus wildcard --summary"`), up from 3. See
`.ai/plans/006-quickterm-wildcard-old-api-compatibility.md` for the evidence and the known misses.

Searching once also saves one Elasticsearch round trip per wildcard request, which matters for the
autocomplete that uses this endpoint.

## Result Assembly
Each hit maps to `{ identifier, term_type, term_string }` where `term_type ∈ {descriptor, qualifier}` and `identifier` is the concept's identifier.
- Duplicates are removed within each part while preserving order; head and body are concatenated.
- The page size is computed per request in `NoPaginator.get_limit`: `min(count, len(items))`, or every
  item for `count=0`. An empty result reports `count="0"`.

Serialization (`dehydrate` + `QuickDecsSerializer`):
- For descriptors: `term` is the label; for qualifiers: prefixed with `/`.
- First tree number is resolved from relational tables to populate `id`:
  - Descriptors: `TreeNumbersListDesc`.
  - Qualifiers: `TreeNumbersListQualif`.
- XML root: `<DeCSTermService version="1.0">` with `<Result count=".." total="..">` and child `<item id="TREE" term="TEXT"/>`.

## Dependencies & Setup
- Configure Elasticsearch host in `settings.py` via `ELASTICSEARCH_DSL` envs.
- Index creation/population (after DB is ready):
  - `python manage.py search_index --rebuild -f --models thesaurus`

## Notes & Edge Cases
- Wildcards apply to `term_string`, word by word, and are case- and accent-insensitive.
- When no `lang` is provided, Spanish entries are excluded (`must_not es-es`).
- Results depend on ES analyzers; `term_string.sort` must be a keyword subfield without a normalizer to sort in the old API's byte order.
- If a term has multiple tree numbers, only the first (lowest) is returned.

## Examples
- JSON
  - Request: `curl -s 'http://localhost:8000/api/thesaurus/quickterm/?query=acute%20abdomen&lang=en&count=3' -H 'Accept: application/json'`
  - Response (shape):
    {
      "meta": { "limit": 3, "offset": 0, "total_count": 3 },
      "objects": [
        { "item": { "attr": { "id": "A01.111.222", "term": "Acute Abdomen" } } },
        { "item": { "attr": { "id": "C23.300.937", "term": "/diagnosis" } } },
        { "item": { "attr": { "id": "A01.111.222", "term": "Acute Abdominal Pain" } } }
      ]
    }

- XML (default format)
  - Request: `curl -s 'http://localhost:8000/api/thesaurus/quickterm/?query=acute%20abdomen&lang=en&count=3'`
  - Response (shape):
    <?xml version="1.0" encoding="utf-8"?>
    <DeCSTermService version="1.0">
      <Result count="3" total="3">
        <item id="A01.111.222" term="Acute Abdomen"/>
        <item id="C23.300.937" term="/diagnosis"/>
        <item id="A01.111.222" term="Acute Abdominal Pain"/>
      </Result>
    </DeCSTermService>
