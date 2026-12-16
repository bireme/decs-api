# -*- coding: utf-8 -*-
"""Named locks for the bugs this branch line fixed.

Each test names the plan it belongs to and the symptom it prevents, so a future
change that reintroduces the bug fails with an explanation rather than a diff.
"""

from unittest import mock

from django.test import SimpleTestCase
from django_elasticsearch_dsl.registries import registry
from elasticsearch.dsl import Q

from api import esearch_functions
from api.tests.support import MUSCLES, SEROTONIN, EndpointTestCase, quick_hit, raw_hit


class WildcardHeadRankingRegression(EndpointTestCase):
	""".ai/plans/006-quickterm-wildcard-old-api-compatibility.md

	'febre a*' led with 'Centro Pan-Americano de Febre Aftosa' where the old API
	leads with 'Febre Aparente'. A wildcard top-2 is score-flat in Elasticsearch,
	and plan 001 had made it deterministic by sorting preferred term first, then
	alphabetically. That tiebreak is superseded here: the old API ranks with
	Lucene classic scoring (length norm, then index order), which
	rank_wildcard_head() reproduces from the hits of a single search.
	"""

	def setUp(self):
		super().setUp()
		# alphabetical order, as fetch_quick_hits() returns it; the longer term
		# comes first alphabetically but the shorter one must lead the top-2
		self.es.quick_hits = [
			raw_hit(SEROTONIN, term_string='Musculos e Serotonina', term_id=2),
			raw_hit(MUSCLES, term_id=1),
		]

	def test_a_wildcard_query_searches_once(self):
		self.get_quickterm(query='musculos s*')

		self.assertEqual(len(self.es.fetch_calls), 1)
		self.assertEqual(self.es.quick_calls, [])

	def test_a_dollar_sign_counts_as_a_wildcard(self):
		self.get_quickterm(query='musculos s$')

		self.assertEqual(len(self.es.fetch_calls), 1)
		self.assertEqual(self.es.quick_calls, [])

	def test_the_top_two_is_ranked_not_alphabetical(self):
		root = self.xml(self.get_quickterm(query='musculos s*'))

		self.assertEqual(root.xpath('//item/@term'), [
			MUSCLES['pt'], 'Musculos e Serotonina',  # head: shorter term first
			'Musculos e Serotonina', MUSCLES['pt'],  # body: alphabetical
		])

	def test_a_plain_query_is_left_to_relevance(self):
		self.es.quick_results = [[quick_hit(MUSCLES)], []]

		self.get_quickterm(query='musculos')

		self.assertEqual(self.es.fetch_calls, [])
		self.assertEqual([call['sort'] for call in self.es.quick_calls], [None, 'Y'])


class CaseInsensitiveWildcardRegression(EndpointTestCase):
	""".ai/plans/006-quickterm-wildcard-old-api-compatibility.md

	'Febre A*' returned nothing while 'febre a*' returned 32 terms: a wildcard
	query is not analyzed, so 'A*' never matched the lowercased, ascii-folded
	tokens of term_string. The wildcard words are now folded before the search.
	"""

	def test_the_wildcard_word_is_lowercased_and_unaccented(self):
		self.get_quickterm(query='FEBRE Síndr*')

		self.assertEqual(self.es.fetch_query(0)['bool']['must'], [
			{'match': {'term_string': 'FEBRE'}},  # analyzed by Elasticsearch
			{'wildcard': {'term_string': 'sindr*'}},
		])


class QuickSearchSortClauseRegression(SimpleTestCase):
	""".ai/plans/001-fix-ordering-terms-quickterm.md — the clauses themselves.

	Elasticsearch is replaced by a mock Search here, so the sort that would be
	sent to the cluster can be asserted without one. (Plan 001's top-2 sort,
	preferred first then alphabetical, was superseded by plan 006; see
	WildcardHeadRankingRegression.)
	"""

	def search_for(self, function=esearch_functions.execute_quick_search, **kwargs):
		search_q = {'index': ['descriptor_term'], 'query': Q('match_all')}

		with mock.patch.object(esearch_functions, 'Search') as search_class:
			function(search_q, **kwargs)

		return search_class.return_value.query.return_value

	def test_the_relevance_top_two_is_left_unsorted(self):
		search = self.search_for()

		search.extra.assert_called_once_with(size=2)
		self.assertFalse(search.extra.return_value.sort.called)

	def test_the_alphabetical_phase_sorts_on_the_case_sensitive_keyword(self):
		# term_string.sort has no normalizer, which is what reproduces the old
		# API's byte order
		search = self.search_for(sort='Y')

		search.sort.assert_called_once_with({'term_string.sort': 'asc'})

	def test_the_wildcard_hits_are_sorted_the_same_way(self):
		search = self.search_for(function=esearch_functions.fetch_quick_hits)

		search.sort.assert_called_once_with({'term_string.sort': 'asc'})


class WildcardMultiWordRegression(EndpointTestCase):
	""".ai/plans/002-fix-wildcard-multiword-quickterm.md

	'transtorno espectro au*' returned nothing, because a truncated quick search
	was sent as one wildcard over the whole field, which cannot skip the words
	in between ('transtorno do espectro autista'). The search now goes word by
	word. Since plan 006 a truncated quick search is a single search, which
	feeds both the top-2 and the alphabetical list.
	"""

	QUERY = 'transtorno espectro au*'

	WORD_BY_WORD = [
		{'match': {'term_string': 'transtorno'}},
		{'match': {'term_string': 'espectro'}},
		{'wildcard': {'term_string': 'au*'}},
	]

	def test_the_search_goes_word_by_word(self):
		self.get_quickterm(query=self.QUERY)

		self.assertEqual(self.es.fetch_query(0)['bool']['must'], self.WORD_BY_WORD)

	def test_it_does_not_fall_back_to_a_whole_string_wildcard(self):
		self.get_quickterm(query=self.QUERY)

		self.assertNotIn({'wildcard': {'term_string.full_field': self.QUERY}},
		                 self.es.fetch_query(0)['bool']['must'])

	def test_the_103_prefix_still_goes_word_by_word(self):
		# the same fix lives on in the 103 builder, which a /term/ bool search uses
		search_q = esearch_functions.get_search_q('103', self.QUERY, None, '1', None, '1')

		self.assertEqual(search_q['query'].to_dict()['bool']['must'], self.WORD_BY_WORD)


class EmptyDocumentRegression(SimpleTestCase):
	"""docs/elasticsearch.md — the empty-documents rebuild.

	elasticsearch-dsl 9.4 routes attribute writes into the internal _d_ dict, so
	django_elasticsearch_dsl's `self._prepared_fields = ...` was swallowed and
	prepare() returned {}: the rebuild filled every index with empty documents
	and still reported success. BaseDocument assigns through object.__setattr__,
	which puts the value in the instance __dict__.
	"""

	def test_prepared_fields_live_in_the_instance_dict(self):
		for document in registry.get_documents():
			with self.subTest(document=document.__name__):
				instance = document()

				self.assertIn('_prepared_fields', instance.__dict__)
				self.assertTrue(instance.__dict__['_prepared_fields'])
