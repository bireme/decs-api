# -*- coding: utf-8 -*-
"""Layer 1 — the top-2 of a wildcard quick search, ranked like the old API.

.ai/plans/006-quickterm-wildcard-old-api-compatibility.md. The old service ran
Lucene classic scoring: a plain word scores by a one-byte length norm, a
wildcard word scores flat, and ties fall back to index order (Portuguese
first, record by record, preferred term first). The hits below are real terms
from the DeCS index (teste, 2026-12-16), with their identifiers and term ids;
each expected top-2 is what srv.bvsalud.org/decsQuickTerm returns.
"""

from unittest import mock

from django.test import SimpleTestCase

from api import esearch_functions
from api.esearch_functions import (
	classic_length_norm,
	fold_wildcard_word,
	quick_items,
	rank_wildcard_head,
)


def hit(term_string, identifier, term_id, preferred='Y', language_code='pt-br',
        term_type='descriptor'):
	return {
		'identifier': identifier,
		'term_type': term_type,
		'term_string': term_string,
		'language_code': language_code,
		'record_preferred_term': preferred,
		'term_id': term_id,
	}


def head_terms(hits, text):
	return [item['term_string'] for item in rank_wildcard_head(hits, text)]


class ClassicLengthNormTest(SimpleTestCase):
	"""1/sqrt(tokens), squeezed into a byte the way Lucene stored it."""

	def test_the_byte_buckets(self):
		self.assertEqual(classic_length_norm('Febre'), 1.0)
		self.assertEqual(classic_length_norm('Febre Aftosa'), 0.625)
		self.assertEqual(classic_length_norm('Febre Suína Africana'), 0.5)
		self.assertEqual(classic_length_norm('Vírus da Febre Aftosa'), 0.5)
		self.assertEqual(classic_length_norm('Centro Pan-Americano de Febre Aftosa'), 0.375)

	def test_hyphens_split_tokens(self):
		self.assertEqual(classic_length_norm('Mosquito-da-Febre-Amarela'),
		                 classic_length_norm('Mosquito da Febre Amarela'))

	def test_a_term_without_word_characters_counts_as_one_token(self):
		self.assertEqual(classic_length_norm('-'), 1.0)


class FoldWildcardWordTest(SimpleTestCase):

	def test_it_lowercases_and_drops_accents(self):
		self.assertEqual(fold_wildcard_word('SÍNDR*'), 'sindr*')
		self.assertEqual(fold_wildcard_word('Ação*'), 'acao*')

	def test_an_ascii_lowercase_word_is_left_alone(self):
		self.assertEqual(fold_wildcard_word('febre*'), 'febre*')


class RankWildcardHeadTest(SimpleTestCase):

	FEBRE_A = [  # alphabetical, as fetch_quick_hits() returns them
		hit('Centro Pan-Americano de Febre Aftosa', 29445, 549355),
		hit('Febre Aftosa', 7244, 344076),
		hit('Febre Amarela', 16325, 367509),
		hit('Febre Aparente', 6977, 343387, preferred='N'),
		hit('Mosquito-da-Febre-Amarela', 2263, 675731, preferred='N'),
	]

	def test_febre_a(self):
		# the three 2-token terms tie on length; index order picks Aparente
		self.assertEqual(head_terms(self.FEBRE_A, 'febre a*'), ['Febre Aparente', 'Febre Aftosa'])

	def test_the_length_norm_needs_a_plain_word(self):
		# wildcard only: every term scores alike, so index order alone decides
		self.assertEqual(head_terms(self.FEBRE_A, 'febr* a*'),
		                 ['Mosquito-da-Febre-Amarela', 'Febre Aparente'])

	def test_asma_skips_a_repeated_term_and_puts_portuguese_first(self):
		hits = [
			hit('Asma', 3138, 251067, language_code='es'),
			hit('Asma', 3138, 332725),
			hit('Asma Brônquica', 3138, 332726, preferred='N'),
			hit('Asmanex', 291, 2390, preferred='N', language_code='en'),
		]

		self.assertEqual(head_terms(hits, 'asma*'), ['Asma', 'Asma Brônquica'])

	def test_sindrome_respi_puts_the_preferred_term_of_a_record_first(self):
		hits = [
			hit('Síndrome Respiratória Bovina', 24494, 393686, preferred='N'),
			hit('Síndrome de Desconforto Respiratório', 13549, 704362, preferred='N'),
			hit('Síndrome do Desconforto Respiratório', 13549, 705604),
		]

		self.assertEqual(head_terms(hits, 'sindrome respi*'), [
			'Síndrome do Desconforto Respiratório',
			'Síndrome de Desconforto Respiratório',
		])

	def test_descriptors_lead_qualifiers_on_a_tie(self):
		hits = [
			hit('Intoxicação', 53, 9, term_type='qualifier'),
			hit('Intoxicação Alimentar', 7000, 8),
		]

		self.assertEqual(head_terms(hits, 'intox*'), ['Intoxicação Alimentar', 'Intoxicação'])

	def test_a_single_hit_gives_a_single_item(self):
		hits = [hit('Febre Aparente', 6977, 343387, preferred='N')]

		self.assertEqual(rank_wildcard_head(hits, 'febre ap*'), [
			{'identifier': 6977, 'term_type': 'descriptor', 'term_string': 'Febre Aparente'},
		])

	def test_no_hits_give_no_head(self):
		self.assertEqual(rank_wildcard_head([], 'zzz*'), [])

	def test_it_stops_once_the_head_is_full(self):
		# a broad prefix returns thousands of hits; only `size` items are built
		hits = [hit('Febre %05d' % n, n, n) for n in range(5000)]

		with mock.patch('api.esearch_functions._quick_item', wraps=esearch_functions._quick_item) as build:
			self.assertEqual(head_terms(hits, 'febre*'), ['Febre 00000', 'Febre 00001'])

		self.assertEqual(build.call_count, 2)

	def test_the_hits_are_not_reordered(self):
		hits = list(self.FEBRE_A)

		rank_wildcard_head(hits, 'febre a*')

		self.assertEqual(hits, self.FEBRE_A)


class QuickItemsTest(SimpleTestCase):

	def test_it_keeps_the_order_and_drops_repeated_terms(self):
		hits = [
			hit('Asma', 3138, 251067, language_code='es'),
			hit('Asma', 3138, 332725),
			hit('Asma Brônquica', 3138, 332726, preferred='N'),
		]

		self.assertEqual(quick_items(hits), [
			{'identifier': 3138, 'term_type': 'descriptor', 'term_string': 'Asma'},
			{'identifier': 3138, 'term_type': 'descriptor', 'term_string': 'Asma Brônquica'},
		])
