# funciones para la busqueda en ElasticSearch y para parsear expresion bool

import math
import re
import struct
import unicodedata

from elasticsearch.dsl import Q, Search
from pyparsing import *
# from django.shortcuts import render
from django.http import Http404


def fold_wildcard_word(word):
	"""Normalize a wildcard word the way the index normalized the tokens.

	term_string is analyzed with lowercase + asciifolding (standard_asciifolding
	in thesaurus/documents.py), but a wildcard query is not analyzed, so 'A*'
	or 'Síndr*' never matches the stored 'a...' / 'sindr...' tokens. Mirror the
	analyzer here: lowercase, then drop the combining marks of the NFKD form.
	"""
	decomposed = unicodedata.normalize('NFKD', word.lower())
	return ''.join(char for char in decomposed if not unicodedata.combining(char))


def truncated_word_must(text, fold=False):
	"""Build word-by-word AND clauses for a truncated (wildcard) quick query.

	Reproduces the old API "palabra a palabra" semantics: each word is AND-ed
	against the analyzed term_string; words containing '*' match as a wildcard,
	the rest as an exact token match. This handles non-contiguous queries like
	'transtorno espectro au*' where intervening words ('do') are skipped, which
	a single wildcard on the whole string (full_field) cannot do.

	fold=True normalizes the wildcard words (fold_wildcard_word) so they match
	regardless of case and accents. The plain words need nothing: 'match' runs
	the analyzer on them already.
	"""
	must = []
	for word in text.split():
		if '*' in word:
			must.append(Q('wildcard', term_string=fold_wildcard_word(word) if fold else word))
		else:
			must.append(Q('match', term_string=word))
	return must


# --- ranking of the quickterm head for a wildcard query ----------------------
#
# The old service (srv.bvsalud.org/decsQuickTerm) ran on Lucene with classic
# (TF-IDF) similarity. Its top-2 for a truncated query follows from that:
#   - a plain word scores by length norm, 1/sqrt(number of tokens), stored in a
#     single byte, so neighbouring lengths tie (3 and 4 tokens share 0.5);
#   - a wildcard word scores a constant, ignoring length;
#   - ties fall back to index order: Portuguese first, then record by record,
#     the preferred term before its synonyms.
# Elasticsearch scores with BM25 and has no field for the old index order, so
# the head is ranked here, from the same hits as the alphabetical list.
# See .ai/plans/006-quickterm-wildcard-old-api-compatibility.md.

LANG_RANK = {'pt-br': 0, 'es': 1, 'en': 2}
TERM_TYPE_RANK = {'descriptor': 0, 'qualifier': 1}

_TOKEN = re.compile(r'\w+')


def _float_to_byte315(value):
	"""Lucene SmallFloat.floatToByte315: a float squeezed into one byte."""
	bits = struct.unpack('>i', struct.pack('>f', value))[0]
	small = bits >> (24 - 3)
	if small <= ((63 - 15) << 3):
		return 0 if bits <= 0 else 1
	if small >= ((63 - 15) << 3) + 0x100:
		return 255
	return small - ((63 - 15) << 3)


def _byte315_to_float(byte):
	"""Lucene SmallFloat.byte315ToFloat, the inverse of _float_to_byte315."""
	if byte == 0:
		return 0.0
	bits = ((byte & 0xff) << (24 - 3)) + ((63 - 15) << 24)
	return struct.unpack('>f', struct.pack('>i', bits))[0]


def classic_length_norm(term_string):
	"""Lucene classic length norm of a term, as the old index stored it.

	Tokens are counted with \\w+, close to the standard tokenizer (both split on
	hyphens and punctuation).
	"""
	tokens = len(_TOKEN.findall(term_string)) or 1
	return _byte315_to_float(_float_to_byte315(1 / math.sqrt(tokens)))


def rank_wildcard_head(hits, text, size=2):
	"""The top `size` terms of a wildcard quick search, ranked like the old API.

	:param hits: raw hits, as fetch_quick_hits() returns them
	:param text: the query, with '*' wildcards
	:return: up to `size` items in the quick_items() shape, without duplicates
	"""
	# the length norm only takes part when a plain word is scored
	scored = any('*' not in word for word in text.split())

	def key(hit):
		return (
			-classic_length_norm(hit['term_string']) if scored else 0,
			LANG_RANK.get(hit['language_code'], len(LANG_RANK)),
			TERM_TYPE_RANK.get(hit['term_type'], len(TERM_TYPE_RANK)),
			hit['identifier'],
			hit['record_preferred_term'] != 'Y',
			hit['term_id'],
		)

	# dedup as we go and stop at `size`: the hits can run to thousands
	head = []
	seen = set()
	for hit in sorted(hits, key=key):
		item = _quick_item(hit)
		item_key = _item_key(item)
		if item_key in seen:
			continue
		seen.add(item_key)
		head.append(item)
		if len(head) == size:
			break
	return head


def get_search_q(op_prefix, text, op=None, status=None, lang_code=None, ths=None):
	"""
	Funcion que a partir de la opcion o prefijo y el texto devuelve: indices donde buscar y la expresion de
	busqueda, expresada con la funcion Q(). Admite wildcard * para opciones words, quick y prefijos de bool que comienzan con 1

	:param op_prefix: 'tree_id' para opcion tree_id
										'words' para opcion words
										 prefijo (de opcion bool) con el que se especifica el indice donde realizar la busqueda.
								     prefijos validos: 101-107 y 401-407,
								     'quick': para api de busqueda rapida
	:param text: Texto a buscar
	:param op: Por defecto None, utilizado para chequear operaciones de AND NOT, cualquier otro valor se ignora
							Si op='AND NOT' utiliza la condicion must_not, en caso contrario utiliza must.
	:param status: estado del termino, 1 si esta activo, por defecto None
	:param lang_code: Idioma del texto a buscar, por defecto None
	:param ths: Thesauro en el que buscar, por defecto None
	:return: Diccionario con llaves ('index', 'query'), cuyos valores son los 'indices' donde realizar la busqueda,
					'query' a ejecutar expresada con la funcion Q(). En correspondencia con operacion o prefijo y texto de entrada.
					En caso de prefijos 105, 106, 405, 407 que involucran los 3 indices y tienen condiciones de termino autorizado
					o sinonimo. Se devuelven prefijo para consulta en indices 'descriptor_term', 'qualifier_term' y
					prefijo para consulta en 'previous_term'. Por ej: search_q['105'] = ['101', '104']

	Example::

	"""
	search_q = {}

	# filtros
	# cdo se genera un solo query filter_gral (status, language_code, term_thesaurus) no se aplica en cada parte, sino al query unico
	if lang_code == None and ths == None:
		filter_gral = []
	elif lang_code == None:
		filter_gral = [Q('term', status=status), Q('term', term_thesaurus=ths)]
	else:
		filter_gral = [Q('term', status=status), Q('term', language_code=lang_code), Q('term', term_thesaurus=ths)]

	filter_preferred = filter_gral + [Q('term', record_preferred_term='Y')]
	filter_synonym = filter_gral + [Q('term', record_preferred_term='N')]

	# condiciones de busqueda must para op_prefix 1## y op_prefix 4##
	if op_prefix == '103' and text.find('*') < 0:
		# "Top 2 most relevant" phase for quickterm: use a relevance-scored
		# phrase query on the analyzed term_string field so multi-word queries
		# like "sindrome respiratoria" match terms containing that phrase.
		# Boost terms where the query appears at the start (match_phrase_prefix)
		# and exact full-field matches (term on .raw).
		must = [Q('match_phrase', term_string={'query': text, 'slop': 1})]
		should = [
			Q('match_phrase_prefix', term_string={'query': text, 'boost': 2}),
			Q('term', term_string__raw={'value': text, 'boost': 5}),
		]

		if lang_code is None:
			search_q[op_prefix] = {
				'index': ['descriptor_term', 'qualifier_term'],
				'query': Q('bool', must=must, should=should,
				           must_not=[Q('match', language_code="es-es")],
				           filter=filter_gral)
			}
		else:
			search_q[op_prefix] = {
				'index': ['descriptor_term', 'qualifier_term'],
				'query': Q('bool', must=must, should=should, filter=filter_gral)
			}
		return search_q[op_prefix]
	elif op_prefix == '103':
		# "Top 2 most relevant" phase for a truncated (wildcard) quickterm query.
		# Use the same word-by-word semantics as the 'quick' branch so the top-2
		# matches non-contiguous queries (e.g. 'transtorno espectro au*'). Do NOT
		# fall through to the 1## full_field wildcard, which is whole-string only.
		must = truncated_word_must(text)
		if lang_code is None:
			search_q[op_prefix] = {
				'index': ['descriptor_term', 'qualifier_term'],
				'query': Q('bool', must=must,
				           must_not=[Q('match', language_code="es-es")],
				           filter=filter_gral)
			}
		else:
			search_q[op_prefix] = {
				'index': ['descriptor_term', 'qualifier_term'],
				'query': Q('bool', must=must, filter=filter_gral)
			}
		return search_q[op_prefix]
	elif op_prefix[0] == '1':
		# texto completo
		if text.find('*') >= 0 :
			# truncated search
			must = [Q('wildcard', term_string__full_field=text)]
		else:
			must = [Q('match', term_string__full_field=text)]
	elif op_prefix[0] == '4':
		# palabra a palabra
		if len(text.split()) == 1:
			# si una sola palabra
			#if text.find('*') >= 0:
				# truncated search, aqui da error wildcard no admite query
			#	must = [Q('wildcard', term_string={"query": text, "analyzer": "keyword_asciifolding"})]
			#else:
			must = [Q('match', term_string={"query": text, "analyzer": "keyword_asciifolding"})]
		else:
			# en los 4** si text tiene mas de una palabra devolver None, esta indexado palabra a palabra
			must = [Q('match_none')]
	elif op_prefix == 'words':
		"""
		return dict(index=['descriptor_term', 'qualifier_term', 'previous_term'],
		            query=Q('bool', must=[Q('match', term_string={"query": text,"operator": "AND"})], filter=filter_gral)
		            )
		"""
		if text.find('*') >= 0 :
			# truncated search
			must_words = [Q('wildcard', term_string=text)]
		else:
			must_words = [Q('match', term_string={"query": text, "operator": "AND"})]

		return dict(index=['descriptor_term', 'qualifier_term'],
		            query=Q('bool', must = must_words, filter=filter_gral)
		            )
	elif op_prefix == 'quick':
		"""
		busqueda rapida: terminos preferidos y sinonimos, en 'descriptor_term', 'qualifier_term'; 
		parabra a palabra, filtro de idioma opcional 
		"""

		if text.find('*') >= 0 :
			# truncated search, word by word (see truncated_word_must), with the
			# wildcard words folded so the search ignores case and accents
			must_words = truncated_word_must(text, fold=True)
		else:
			must_words = [Q('match', term_string={"query": text, "operator": "AND"})]

		# must_not es-es si lang_code == None
		if lang_code == None:
			query_q = Q('bool', must = must_words,
			            must_not=[Q('match', language_code="es-es")], filter=filter_gral)
		else:
			query_q = Q('bool', must = must_words, filter=filter_gral)

		return dict(index=['descriptor_term', 'qualifier_term'],
		            query=query_q
		            )
	elif op_prefix == 'tree_id':
		return dict(index=['descriptor_treenumber', 'qualifier_treenumber'],
	            query=Q('bool', filter=[Q('term', tree_number=text), Q('match', identifier__thesaurus_id=ths)])
	            )
	else:
		# prefijo no valido
		return dict(index=['descriptor_term'],
		            query=Q('match_none'))

	# must_4_1 = [Q('match', term_string={"query": text, "operator": "AND"})]

	if op_prefix in ['101', '102', '103', '401', '402', '403']:
		# terminos preferidos o sinonimos
		search_q[op_prefix] = {'index': ['descriptor_term', 'qualifier_term']}
	elif op_prefix in ['104', '404']:
		# terminos historicos
		search_q[op_prefix] = {'index': ['previous_term']}
	elif op_prefix in ['107', '407']:
		# terminos preferidos, sinonimos o historicos
		search_q[op_prefix] = {'index': ['descriptor_term', 'qualifier_term', 'previous_term']}
	else:
		# preferidos o historicos, sinonimos o historicos (105, 106, 405, 406)
		search_q[op_prefix] = {'index': ['descriptor_term', 'qualifier_term', 'previous_term'],
		                    'filter_gral': False}

	if op_prefix in ['101', '401']:
		# 101 - campo entero, término autorizado
		# 401 - palabra a palabra, término autorizado
		search_q[op_prefix]['query'] = Q('bool', must=must, filter=filter_preferred)
	elif op_prefix in ['102', '402']:
		# 102 - campo entero, términos sinónimos
		# 402 - palabra a palabra, términos sinónimos
		search_q[op_prefix]['query'] = Q('bool', must=must, filter=filter_synonym)
	elif op_prefix in ['103', '403', '104', '404', '107', '407']:
		# 103 - campo entero, término autorizado y términos sinónimos
		# 403 - palabra a palabra, término autorizado y términos sinónimos
		# 104 - campo entero, términos históricos
		# 404 - palabra a palabra, términos históricos
		# 107 - campo entero, término autorizado, términos sinónimos y términos históricos
		# 407 - palabra a palabra, término autorizado, términos sinónimos y términos

		if lang_code == None: # must_not es-es si lang_code == None, caso quick search exact terms
			search_q[op_prefix]['query'] = Q('bool', must=must, must_not=[Q('match', language_code="es-es")], filter=filter_gral)
		else:
			search_q[op_prefix]['query'] = Q('bool', must=must, filter=filter_gral)
	else:
		# 105 - campo entero, término autorizado y términos históricos
		search_q['105'] = ['101', '104']

		# 106 - campo entero, término sinoimo y términos históricos
		search_q['106'] = ['102', '104']

		# 405 - palabra a palabra, término autorizado y términos históricos
		search_q['405'] = ['401', '404']

		# 406 - palabra a palabra, término sinoimo y términos históricos
		search_q['406'] = ['402', '404']

	return search_q[op_prefix]


def execute_simple_search(simple_search):
	"""
	Ejecuta una busqueda en ElasticSearch y devuelve los terminos encontrados en diferentes indices.
	Se utiliza en opcion words y tree_id

	:param simple_search: diccionario con llaves 'index', 'query'; Indices donde buscar y consulta a ejecutar expresada con Q().
												Resultado de la funcion get_search_q
	:return: listado de terminos que satisfacen la busqueda, como diccionario con llaves {'identifier', 'term_type'},
					'identifier': id del descriptor o calificador, 'term_type': tipo de termino: descriptor o calificador,
	"""
	result = []
	#raise Http404(simple_search)
	s = Search(index=simple_search['index']).query(simple_search['query'])
	s.execute()
	#raise Http404(s.count())

	for hit in s.scan():
		if hit.meta.index == 'descriptor_term':
			item = {'identifier': hit.identifier_concept.identifier.pk,
			        'term_type': 'descriptor',
			        }
		elif hit.meta.index == 'qualifier_term':
			item = {'identifier': hit.identifier_concept.identifier.pk,
			        'term_type': 'qualifier',
			        }
		elif hit.meta.index == 'previous_term':
			item = {'identifier': hit.identifier_id,
			        'term_type': 'descriptor',
			        }
		elif hit.meta.index == 'descriptor_treenumber':
			item = {'identifier': hit.identifier.pk,
			        'term_type': 'descriptor',
			        }
		elif hit.meta.index == 'qualifier_treenumber':
			item = {'identifier': hit.identifier.pk,
			        'term_type': 'qualifier',
			        }
		if item not in result:
			result.append(item)

	# raise Http404(result)
	return result

def fetch_quick_hits(simple_search):
	"""
	Ejecuta la busqueda alfabetica de la opcion 'quick' y devuelve cada hit, en orden, con los campos que
	necesitan tanto el listado alfabetico (quick_items) como el ranking del top-2 de una busqueda truncada
	(rank_wildcard_head). Es el unico punto de contacto con ElasticSearch de una busqueda truncada.

	:param simple_search: diccionario con llaves 'index', 'query'. Resultado de la funcion get_search_q
	:return: listado de diccionarios con llaves 'identifier', 'term_type', 'term_string', 'language_code',
					'record_preferred_term', 'term_id' (pk del termino), ordenado por term_string.sort
	"""
	# sort on case-sensitive keyword (no normalizer) to match old API byte order
	s = Search(index=simple_search['index']).query(simple_search['query']).sort({'term_string.sort':'asc'}).extra(size=1000)
	total = s.count()
	s = s[0:total]  # obtener todos para que salga bien 'total' de resultados

	response = s.execute()

	hits = []
	for hit in response:
		hits.append({
			'identifier': hit.identifier_concept.identifier.pk,
			'term_type': 'descriptor' if hit.meta.index == 'descriptor_term' else 'qualifier',
			'term_string': hit.term_string,
			'language_code': hit.language_code,
			'record_preferred_term': hit.record_preferred_term,
			'term_id': int(hit.meta.id),
		})

	return hits


def _quick_item(hit):
	"""Un item de la respuesta: {'identifier', 'term_type', 'term_string'}."""
	return {'identifier': hit['identifier'],
	        'term_type': hit['term_type'],
	        'term_string': hit['term_string'],
	        }


def _item_key(item):
	"""Llave hashable de un item, para descartar repetidos en tiempo lineal."""
	return (item['identifier'], item['term_type'], item['term_string'])


def quick_items(hits):
	"""
	Reduce los hits de fetch_quick_hits a los items de la respuesta, sin repetidos y en el mismo orden.

	:return: listado de diccionarios con llaves {'identifier', 'term_type', 'term_string'}
	"""
	items = []
	seen = set()
	for hit in hits:
		item = _quick_item(hit)

		#No devolver los repetidos (un set: 'item not in items' era cuadratico)
		item_key = _item_key(item)
		if item_key not in seen:
			seen.add(item_key)
			items.append(item)

	return items


def execute_quick_search(simple_search, sort=None):
	"""
	Ejecuta una busqueda en ElasticSearch y devuelve los terminos preferidos y sinonimos encontrados en diferentes indices.
	Se utiliza en opcion 'quick' para busquedas sin truncamiento; una busqueda truncada usa fetch_quick_hits.

	:param simple_search: diccionario con llaves 'index', 'query'; Indices donde buscar, ctdad de terminos a devolver
					 y consulta a ejecutar expresada con Q(). Resultado de la funcion get_search_q
	:param sort: None para los 2 terminos mas relevantes, cualquier otro valor para el listado alfabetico completo
	:return: listado de terminos preferidos y sinonimos que satisfacen la busqueda, como diccionario con llaves {'identifier', 'term_type', 'term_string'},
					'identifier': id del descriptor o calificador, 'term_type': tipo de termino, descriptor o calificador,
					'term_string': texto del termino
	"""
	if sort != None:
		return quick_items(fetch_quick_hits(simple_search))

	s = Search(index=simple_search['index']).query(simple_search['query']).extra(size=2)
	response = s.execute()

	return quick_items(
		{'identifier': hit.identifier_concept.identifier.pk,
		 'term_type': 'descriptor' if hit.meta.index == 'descriptor_term' else 'qualifier',
		 'term_string': hit.term_string,
		 }
		for hit in response
	)

def complex_search(list_in, status, lang_code, ths, last_op=None):
	"""
	Funcion recursiva que ejecuta la busqueda a partir de una lista de condiciones booleanas anidadas

	:param list_in: Lista de condiciones booleanas
	:param last_op: Operador booleano que enlaza las condiciones. Valores validos: AND, OR, AND NOT, None en caso de una
									condicion de busqueda sencilla sin operadores booleanos
	:return: listado de terminos obtenidos como resultado de la busqueda, como diccionario con llaves {'identifier', 'term_type'},
					'identifier': id del descriptor o calificador, 'term_type': tipo de termino, descriptor o calificador
	"""
	len_in = len(list_in)
	type_in = type(list_in)
	r_querys = []
	result = []

	if len_in == 1:
		if type_in == list:
			search_q = get_search_q('407', list_in[0], last_op, status, lang_code, ths)
			result = execute_simple_search(search_q)
	elif len_in == 2:
		if type_in == list:
			search_q = get_search_q(list_in[0], list_in[1], last_op, status, lang_code, ths)
			if list_in[0] in ['105', '106', '405', '406']:
				# los 3 indices con condiciones de autorizado o sinonimos, llevan search independientes
				elem = [[search_q[0], list_in[1]], 'OR', [search_q[1], list_in[1]]]
				result = complex_search(elem, status, lang_code, ths)
			else:
				result = execute_simple_search(search_q)
	elif len_in >= 3:
		if type_in == list:
			op = list_in[1]
			# if list_in[1] != 'AND' and list_in[1] != 'OR' and list_in[1] != "AND NOT":
			if op not in ['AND', 'OR', "AND NOT"]:
				return result

			for elem in list_in:
				if type(elem) == list:
					# r_querys.append(complex_search(elem, lang_code, ths, list_in[1]))
					r_querys.append(complex_search(elem, status, lang_code, ths, op))

			# if list_in[1] == 'AND NOT' or list_in[1] == 'AND':
			#if op in ['AND', 'AND NOT']:
			if op == 'AND':
				# intersect arrays (intersect)
				count_querys = len(r_querys)
				for i in range(count_querys-1):
					i_querys = [x for x in r_querys[i] if x in r_querys[i+1]]
					r_querys[i + 1] = i_querys

				result = r_querys[i + 1]

			elif op == 'AND NOT':
				# difference of arrays (difference)
				count_querys = len(r_querys)
				for i in range(count_querys - 1):
					i_querys = [x for x in r_querys[i] if x not in r_querys[i + 1]]
					r_querys[i + 1] = i_querys

				result = r_querys[i + 1]

			else:
				# merge arrays (union)
				count_querys = len(r_querys)
				u_querys = r_querys[0]
				for i in range(1, count_querys):
					for x in r_querys[i]:
						if x not in u_querys:
							u_querys.append(x)

				result = u_querys

	return result

def f_parse(query_string):
	"""
	Funcion para parsear una expresion booleana, donde:
	 - los términos son conectados por operadores booleanos AND, OR y AND NOT .
	 - Se puede especificar en que índice se hará la búsqueda, mediante el uso de prefijos

	:param query_string: Expresion booleana. Admite caracteres latin1. Reconoce expresiones anidadas.
											 En la expresion no se reconocen parentesis para agrupar pq los terminos pueden contenerlos
	:return: Condiciones de la expresion booleana expresadas como listas (array of arrays)

	Example::
		query_string: '401 Supply OR (401 Rural AND 401 Water)'
		return: [['401', 'Supply'], 'OR', [['401', 'Rural'], 'AND', ['401', 'Water']]]
		query_string: '(401 Supply AND NOT 401 Water) AND 401 Rural'
		return: [[['401', 'Supply'], 'AND NOT', ['401', 'Water']], 'AND', ['401', 'Rural']]
		query_string: '101 Abdomen, Acute AND 103 Acute Abdomen'
		return: [['101', 'Abdomen, Acute'], 'AND', ['103', 'Acute Abdomen']]
	"""
	# ParserElement.enablePackrat()

	prefix = oneOf("101 102 103 104 105 106 107 401 402 403 404 405 406 407")
	intl_printables = pyparsing_unicode.Latin1.printables
	word = Word(intl_printables, excludeChars=['(', ')'])
	# word = Word(intl_printables)
	search_text = OneOrMore(word, stopOn=oneOf("AND OR")).setName("search_text")
	words = Combine(search_text("search_text"), adjacent=False, joinString=" ")

	prefix_text = prefix + words
	content = OneOrMore(prefix_text | words)
	expr = infix_notation(Group(content), [('AND NOT', 2, opAssoc.RIGHT,),
	                                           ('AND', 2, opAssoc.LEFT,),
	                                           ('OR', 2, opAssoc.LEFT,)])
	try:
		result = expr.parseString(query_string, parseAll=True)[0]
	except ParseException:
		# Error analizando la expresion bool
		raise Http404("Error parsing bool expresion.")
	else:
		result_list = result.asList()
		return result_list
