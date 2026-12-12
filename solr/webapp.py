"""Local web interface for the F1 Solr collection.

Every system of queries.json can be searched, grouped by family; each family is one of the retrieval
pipelines of the course slides "Information Retrieval Pipelines" (its slide number is shown):
    lexical systems (slide 1)          sent to Solr as they are, with highlighting, facets and pages
    "synonyms", "prf" (slides 2 and 3) the query is rewritten first (search.expand_query), then
                                       searched like the lexical system they are based on
    "semantic", "hybrid", "rerank"     ranked in Python by search.run (slides 7+8, 11 and 13); the
     (neural)                          top NEURAL_ROWS documents are then read from Solr, filtered
                                       by season and paginated here
"""
import difflib
import json
import os
import re
import threading
from collections import Counter, OrderedDict
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import search as pipelines

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, 'web')
SOLR_URL = os.environ.get('SOLR_URL', 'http://localhost:8983/solr/f1/select')
with open(os.path.join(HERE, 'queries.json'), encoding='utf-8') as file:
    CONFIG = json.load(file)
SYSTEMS = CONFIG['systems']
FAMILIES = [{'key': key, **{k: v for k, v in family.items() if k != 'systems'},
             'systems': [{'name': name, 'label': label, 'mode': SYSTEMS[name].get('mode', 'lexical')}
                         for name, label in family['systems'].items()]}
            for key, family in CONFIG['families'].items()]
NEURAL = ('semantic', 'hybrid', 'rerank')
EXPANSION = ('synonyms', 'prf')
NEURAL_ROWS = 50  # documents ranked by a neural system, shown 10 per page
_neural_lock = threading.Lock()  # one model run at a time (the models are loaded once, on first use)
_neural_cache = OrderedDict()  # (system, query, type, seasons) -> ranked documents, last 32 searches
# Fields that hold a single value in our schema; the schemaless core guesses every text field as
# multivalued, so its single values come back as one-element lists and are unwrapped.
with open(os.path.join(HERE, 'schema.json'), encoding='utf-8') as file:
    SINGLE_VALUED = {f['name'] for f in json.load(file)['add-field'] if not f.get('multiValued')}
NEEDS = [{'id': n['id'], 'need': n['need'], 'type': n['type'], 'q': n['q'], 'q_nl': n['q_nl']}
         for n in CONFIG['needs']]
# A query equal to the keyword or the natural-language query of an information need is searched as in
# the evaluation: lexical systems get its keywords and neural ones its natural-language query (and the
# keywords for their lexical stage), so the web application shows the top 10 that were judged.
NEED_BY_QUERY = {' '.join(n[key].split()): n for n in NEEDS for key in ('q', 'q_nl')}

TYPES = ('race', 'driver', 'team', 'circuit')
ROWS = 10
TEXT_FIELDS = 'summary,background,qualifying,race,post_race,other,biography,history,layout,events'
FIELDS = ('id,title,type,score,summary,season,date,circuit,country,locality,nationality,winner,'
          'winning_team,wins,championships,first_season,last_season,word_count,wikipedia_url')
# Private-use characters mark highlighted words; the browser turns them into <mark> safely.
HL_PRE, HL_POST = '', ''
# Name fields keep words whole (no stemming), so they are where misspelled names are matched.
NAME_FIELDS = 'title,drivers,teams,winner,podium,circuit,locality,names,grands_prix'


def season_filter(start, end):
    """Races have one season; drivers and teams have the list of seasons they took part in."""
    if start is None and end is None:
        return None
    span = f'[{start if start is not None else "*"} TO {end if end is not None else "*"}]'
    return f'season:{span} OR seasons:{span}'


def core_url(core=None):
    """URL of a core: SOLR_URL points to the main one, other systems may name their own."""
    return SOLR_URL if not core else SOLR_URL.replace('/f1/select', f'/{core}/select')


def solr(params, core=None):
    with urlopen(f'{core_url(core)}?{urlencode(params)}', timeout=10) as response:
        return json.load(response)


TOKEN = re.compile(r'"[^"]*"|\S+')
WORD = re.compile(r"^[^\W\d_][\w'-]{3,}$")  # plain words of 4+ letters, no operators or syntax


def unknown_words(query):
    """Words of the query that appear in no document, found with one request (a count per word)."""
    words = sorted({t for t in TOKEN.findall(query)
                    if WORD.match(t) and t not in ('AND', 'OR', 'NOT')})
    if not words:
        return []
    params = [('q', '*:*'), ('rows', 0), ('facet', 'true'), ('wt', 'json')]
    for i, word in enumerate(words):
        params += [('facet.query', f'{{!edismax qf=all_text v=$w{i}}}'), (f'w{i}', word)]
    counts = list(solr(params)['facet_counts']['facet_queries'].values())
    return [word for word, count in zip(words, counts) if count == 0]


def fuzzy_query(query, words):
    """Allows one typo in short words and two in longer ones, only for the unknown words."""
    return ''.join(f'{t}~{1 if len(t) <= 5 else 2}' if t in words else t
                   for t in re.split(r'("[^"]*"|\s+)', query))


def correct(query, words):
    """Replaces each unknown word by the most similar word found in the collection.

    A fuzzy search over the name fields and the text lists the words within one or two letters
    of each unknown word, and the
    closest one wins (ties go to the most frequent), so "hmlton" becomes "hamilton" and not
    "chilton". The corrected query is then searched normally, keeping the usual ranking.
    """
    data = solr([('q', fuzzy_query(query, words)), ('defType', 'edismax'),
                 ('qf', f'{NAME_FIELDS.replace(",", " ")} all_text'),
                 ('rows', 50), ('fl', 'id'), ('wt', 'json'), ('hl', 'true'), ('hl.method', 'unified'),
                 ('hl.fl', f'{NAME_FIELDS},{TEXT_FIELDS}'), ('hl.snippets', 5), ('hl.requireFieldMatch', 'false'),
                 ('hl.tag.pre', HL_PRE), ('hl.tag.post', HL_POST)])
    text = ' '.join(f for doc in data.get('highlighting', {}).values() for field in doc.values() for f in field)
    marks = re.findall(f'{HL_PRE}(.*?){HL_POST}', text)
    counts = Counter(re.sub(r"['’]s$", '', m.lower()) for m in marks)
    fixed = query
    for word in words:
        # Similarity rounded to 0.1, so that a common spelling beats a rare near-identical typo.
        options = [(round(difflib.SequenceMatcher(None, word.lower(), m).ratio(), 1), n, m)
                   for m, n in counts.items() if ' ' not in m]
        options = [o for o in options if o[0] >= 0.6]
        if options:
            fixed = re.sub(rf'(?<![\w"]){re.escape(word)}(?![\w~])', max(options)[2], fixed)
    return fixed if fixed != query else None


def parse_year(value):
    if not value:
        return None
    year = int(value)
    if not 1950 <= year <= 2100:
        raise ValueError('Seasons must be between 1950 and 2100.')
    return year


def neural_ranking(system, query, query_nl, doc_type, seasons):
    """Top NEURAL_ROWS documents of a semantic, hybrid or rerank system, as search.run gives them."""
    key = (system, query, query_nl, doc_type, seasons)
    if key in _neural_cache:
        _neural_cache.move_to_end(key)
        return _neural_cache[key]
    need = {'q': query, 'q_nl': query_nl, 'type': None if doc_type == 'all' else doc_type,
            'filters': [seasons] if seasons else []}
    with _neural_lock:
        ranked = pipelines.run(SYSTEMS, system, need, NEURAL_ROWS)
    _neural_cache[key] = ranked
    if len(_neural_cache) > 32:
        _neural_cache.popitem(last=False)
    return ranked


def neural_search(system, query, query_nl, doc_type, seasons, page):
    """Response of a neural system: its ranking, with the fields and highlights of each document read
    from Solr (dense retrieval cannot filter by season, so the season filter is applied here)."""
    ranked = neural_ranking(system, query, query_nl, doc_type, seasons)
    ids = [doc['id'] for doc in ranked]
    params = [('q', '{!terms f=id}' + ','.join(ids)), ('rows', len(ids) or 1), ('fl', FIELDS), ('wt', 'json'),
              ('hl', 'true'), ('hl.method', 'unified'), ('hl.q', query), ('hl.qparser', 'edismax'),
              ('qf', SYSTEMS['boosted']['qf']), ('hl.fl', TEXT_FIELDS), ('hl.snippets', 2), ('hl.fragsize', 180),
              ('hl.fragsizeIsMinimum', 'false'), ('hl.requireFieldMatch', 'false'),
              ('hl.tag.pre', HL_PRE), ('hl.tag.post', HL_POST)]
    if seasons:
        params.append(('fq', seasons))
    data = solr(params) if ids else {'response': {'docs': []}, 'highlighting': {}}
    found = {doc['id']: doc for doc in data['response']['docs']}
    highlighting = data.get('highlighting', {})
    docs = []
    for item in ranked:
        doc = found.get(item['id'])
        if not doc:
            continue  # outside the chosen seasons
        doc['score'] = item['score']
        if item.get('passage'):
            doc['passage'], doc['section'] = item['passage'], item['section']
        fragments = [f for field in highlighting.get(doc['id'], {}).values() for f in field]
        doc['snippet'] = ' … '.join(' '.join(f.split()) for f in fragments[:2])
        docs.append(doc)
    start = (page - 1) * ROWS
    return {
        'total': len(docs),
        'page': page,
        'pages': (len(docs) + ROWS - 1) // ROWS,
        # counts of the ranked documents only: with a type filter, the other types are unknown
        'types': dict(Counter(doc['type'] for doc in docs)),
        'types_partial': doc_type != 'all',
        'results': docs[start:start + ROWS],
        'ranked': len(ranked),
    }


class SearchHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=WEB_DIR, **kwargs)

    def log_message(self, format, *args):
        if '/api/' in self.path:
            super().log_message(format, *args)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/api/needs':
            return self.send_json(200, {'needs': NEEDS})
        if path == '/api/systems':
            return self.send_json(200, {'families': FAMILIES, 'final': CONFIG['final'], 'rows': NEURAL_ROWS})
        if path != '/api/search':
            return super().do_GET()

        params = parse_qs(urlsplit(self.path).query)
        get = lambda name, default='': params.get(name, [default])[0].strip()
        query, doc_type, system = get('q'), get('type', 'all'), get('system', CONFIG['final'])
        try:
            page = int(get('page', '1'))
            start, end = parse_year(get('from')), parse_year(get('to'))
            if not query:
                raise ValueError('Enter a search term.')
            if doc_type not in ('all',) + TYPES:
                raise ValueError('Choose a valid document type.')
            if system not in SYSTEMS:
                raise ValueError('Choose a valid ranking system.')
            if page < 1:
                raise ValueError('Page must be greater than zero.')
            if start and end and start > end:
                raise ValueError('The first season must not be after the last one.')
        except ValueError as error:
            message = str(error) if 'invalid literal' not in str(error) else 'Use numbers for page and seasons.'
            return self.send_json(400, {'error': message})

        mode = SYSTEMS[system].get('mode', 'lexical')
        known = NEED_BY_QUERY.get(' '.join(query.split()))
        # the evaluation filtered by the type of the need unless the system says otherwise (filter_type)
        evaluated_type = known and (known['type'] if SYSTEMS[system].get('filter_type', True) else 'all')
        as_evaluated = bool(known) and doc_type == evaluated_type and not start and not end
        corrected = None
        try:
            typos = unknown_words(query) if get('exact') != '1' and not known else []
            corrected = correct(query, typos) if typos else None
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError, KeyError):
            pass  # the main search below reports the error
        seasons = season_filter(start, end)

        if mode in NEURAL:
            try:
                keywords = known['q'] if known else corrected or query
                natural = known['q_nl'] if known else corrected or query
                response = neural_search(system, keywords, natural, doc_type, seasons, page)
            except HTTPError as error:
                if 'f1_passages' in error.url:
                    return self.send_json(503, {'error': 'Semantic search needs the passage core f1_passages: '
                                                         'run `make embed` in pipeline/ and solr/startup.sh again.'})
                message = error.read().decode('utf-8', errors='replace')
                return self.send_json(502, {'error': f'Solr rejected the search: {message[:500]}'})
            except (URLError, TimeoutError, ConnectionError) as error:
                return self.send_json(503, {'error': f'Cannot reach Solr at {core_url()}: {error}'})
            except (ImportError, OSError) as error:
                return self.send_json(503, {'error': f'The neural model could not be loaded: {error}'})
            return self.send_json(200, {'corrected': corrected, 'marks': [HL_PRE, HL_POST], 'mode': mode,
                                        'need': known and known['id'], 'as_evaluated': as_evaluated,
                                        'evaluated_type': evaluated_type, **response})

        expansion = None
        extra_params = []
        searched = known['q'] if known else corrected or query
        orig_system = system
        if mode in EXPANSION:
            need = {'q': searched, 'q_nl': searched, 'type': None if doc_type == 'all' else doc_type,
                    'filters': [seasons] if seasons else []}
            try:
                searched, expansion = pipelines.expand_query(SYSTEMS, system, need)
            except HTTPError as error:
                message = error.read().decode('utf-8', errors='replace')
                return self.send_json(502, {'error': f'Solr rejected the search: {message[:500]}'})
            except (URLError, TimeoutError, ConnectionError) as error:
                return self.send_json(503, {'error': f'Cannot reach Solr at {core_url()}: {error}'})
            system = SYSTEMS[system]['base']

        core = SYSTEMS[system].get('core')
        settings = {k: v for k, v in SYSTEMS[system].items() if k not in ('filter_type', 'core')}
        if mode in EXPANSION and SYSTEMS[orig_system].get('isolate_pf2', True) and expansion:
            settings, searched, extra_params = pipelines.prf.isolated_query(
                settings, known['q'] if known else corrected or query, expansion)
        filters = []
        if doc_type != 'all':
            filters.append(f'{{!tag=type}}type:{doc_type}')
        if seasons:
            filters.append(seasons)
        query_params = [
            *settings.items(),
            *extra_params,
            ('q', searched),
            ('start', (page - 1) * ROWS),
            ('rows', ROWS),
            ('fl', FIELDS),
            ('sort', 'score desc'),
            ('wt', 'json'),
            ('facet', 'true'),
            # the schemaless core cannot facet on a text field; Solr adds a string copy, type_str
            ('facet.field', '{!ex=type}' + ('type_str' if core else 'type')),
            ('hl', 'true'),
            ('hl.method', 'unified'),
            ('hl.fl', TEXT_FIELDS),
            ('hl.snippets', 2),
            ('hl.fragsize', 180),
            ('hl.fragsizeIsMinimum', 'false'),
            ('hl.tag.pre', HL_PRE),
            ('hl.tag.post', HL_POST),
            *[('fq', f) for f in filters],
        ]

        try:
            data = solr(query_params, core)
            results = data['response']
            counts = data['facet_counts']['facet_fields']['type_str' if core else 'type']
        except HTTPError as error:
            message = error.read().decode('utf-8', errors='replace')
            return self.send_json(502, {'error': f'Solr rejected the search: {message[:500]}'})
        except (URLError, TimeoutError) as error:
            return self.send_json(503, {'error': f'Cannot reach Solr at {core_url(core)}: {error}'})
        except (json.JSONDecodeError, KeyError, TypeError) as error:
            return self.send_json(502, {'error': f'Unexpected response from Solr: {error}'})

        highlighting = data.get('highlighting', {})
        for doc in results['docs']:
            for field, value in doc.items():
                if field in SINGLE_VALUED and isinstance(value, list):
                    doc[field] = value[0] if value else None
            fragments = [f for field in highlighting.get(doc['id'], {}).values() for f in field]
            doc['snippet'] = ' … '.join(' '.join(f.split()) for f in fragments[:2])

        total = results['numFound']
        self.send_json(200, {
            'corrected': corrected,
            'mode': mode,
            'need': known and known['id'],
            'as_evaluated': as_evaluated,
            'evaluated_type': evaluated_type,
            'expansion': expansion,
            'total': total,
            'page': page,
            'pages': (total + ROWS - 1) // ROWS,
            'types': dict(zip(counts[::2], counts[1::2])),
            'results': results['docs'],
            'marks': [HL_PRE, HL_POST],
        })

    def send_json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', '8000'))
    server = ThreadingHTTPServer(('127.0.0.1', port), SearchHandler)
    print(f'F1 Search is running at http://localhost:{port} (Ctrl+C to stop)')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nStopping F1 Search.')
        server.server_close()
