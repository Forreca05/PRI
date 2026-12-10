"""Runs every information need of queries.json on every system and prepares the judgements.

Every system belongs to a family of queries.json, and every family is one of the retrieval
pipelines of the course slides ("Information Retrieval Pipelines"); the slide number is in its key:

    mode        slide  pipeline                              code
    (none)        1    BM25 baseline (and its ablation)      Solr parameters, search()
    "synonyms"    2    Query reformulation (thesaurus)       synonyms.py + synonyms.txt
    "prf"         3    Pseudo-relevance feedback             prf.py
    "semantic"   7+8   Dense retrieval, multi-vector docs    semantic.py (q_nl, or "query": "q";
                                                             "aggregation": max, mean or sum3)
    "hybrid"     11    Hybrid retrieval (RRF)                semantic.rrf ("fuse": [a, b], "rrf_k")
    "rerank"     13    Cross-encoder re-ranking              rerank.py (top "depth" of "base";
                                                             "model", "fusion": rrf | interpolate, "alpha")

The relevance judgements (slide 18 for the LLM ones) are in qrels/ and llm_judge.py.
run() is also used by the web application (webapp.py), with any query and filters.
Run with system names as arguments to run only those (e.g. search.py semantic hybrid).

Outputs:
    results/<system>.json   - top 10 ids per need, in rank order
    results/expansions/<system>.json - terms added to each query by prf and synonyms systems
    qrels/<need>.csv        - one row per retrieved document; fill the 'relevant' column with 1 or 0.
                              Judgements already made are kept, new documents are appended.
"""
import csv
import json
import os
import sys
import urllib.parse
import urllib.request

import prf
import rerank
import semantic
import synonyms

SOLR = 'http://localhost:8983/solr/{core}/select'
HERE = os.path.dirname(os.path.abspath(__file__))
TOP = 10
SNIPPET_FIELDS = 'summary,background,qualifying,race,post_race,other,biography,history,layout,events'


def search(params: dict, need: dict, rows: int = TOP) -> list:
    """BM25 search of need['q'] with the Solr parameters of a lexical system: [{id, title, score, snippet}].
    need['type'] (if any) filters by document type, need['filters'] (if any) adds more Solr filters."""
    params = dict(params)
    filter_type = params.pop('filter_type', True)  # the baselines search the whole collection
    core = params.pop('core', 'f1')  # the schemaless baseline has its own core
    extra = need.get('extra_params', [])
    query = [*params.items(), *extra, ('q', need['q']), ('fl', 'id,title,score'),
             ('rows', rows), ('hl', 'true'), ('hl.fl', SNIPPET_FIELDS), ('hl.snippets', 2),
             ('hl.fragsize', 160), ('hl.method', 'unified')]
    if filter_type and need.get('type'):
        query.append(('fq', f'type:{need["type"]}'))
    query += [('fq', f) for f in need.get('filters', [])]
    with urllib.request.urlopen(f'{SOLR.format(core=core)}?{urllib.parse.urlencode(query)}') as response:
        data = json.load(response)
    docs = data['response']['docs']
    for doc in docs:
        if isinstance(doc['title'], list):  # schemaless guesses every text field as multivalued
            doc['title'] = doc['title'][0]
        fragments = [f for field in data['highlighting'].get(doc['id'], {}).values() for f in field]
        doc['snippet'] = ' '.join(' ... '.join(fragments[:2]).replace('<em>', '[').replace('</em>', ']').split())
    return docs


EXPANSIONS = {}  # system -> need -> terms added to its query


def expand_query(systems: dict, name: str, need: dict) -> tuple:
    """Slides 2 and 3: the rewritten keyword query of a "synonyms" or "prf" system, and the added terms."""
    params = systems[name]
    if params['mode'] == 'synonyms':
        return synonyms.expand(need['q'], params.get('weight', 0.5), dedupe=params.get('dedupe', True),
                               normalize=params.get('normalize', True))
    base_params = systems[params['base']]
    doc_type = need.get('type') if base_params.get('filter_type', True) else None
    feedback = run(systems, params['base'], need, params.get('docs', 10))  # first pass, assumed relevant
    query, added = prf.expand(
        need['q'], feedback, terms=params.get('terms', 10),
        min_docs=params.get('min_docs', 3), weight=params.get('weight', 0.5),
        doc_type=doc_type, type_idf=params.get('type_idf', True), max_df=params.get('max_df', 0.35),
        exclude_entities=params.get('exclude_entities', True),
        score_weighted=params.get('score_weighted', True),
        field_weighted=params.get('field_weighted', True),
        rm3_norm=params.get('rm3_norm', True),
    )
    return query, [f'{term}^{boost}' for term, boost in added]


def run(systems: dict, name: str, need: dict, rows: int = TOP) -> list:
    """Top documents of one system for one need, whatever its mode.
    need: {'q': keyword query, 'q_nl': natural-language query, 'type': document type or None,
           'filters': optional extra Solr filters for the lexical searches}."""
    params = systems[name]
    mode = params.get('mode')
    if mode == 'semantic':
        doc_type = need.get('type') if params.get('filter_type', True) else None
        return semantic.semantic_search(need[params.get('query', 'q_nl')], doc_type, params.get('section'),
                                        rows, params.get('aggregation', 'max'))
    if mode == 'hybrid':
        depth = params.get('depth', 100)
        return semantic.rrf([run(systems, s, need, depth) for s in params['fuse']], rows,
                            params.get('rrf_k', semantic.RRF_K))
    if mode == 'rerank':
        candidates = run(systems, params['base'], need, params.get('depth', 50))
        return rerank.rerank(need['q_nl'], candidates, rows, params.get('model', rerank.MODEL),
                             params.get('fusion'), params.get('alpha', 0.5))
    if mode in ('prf', 'synonyms'):
        query, added = expand_query(systems, name, need)
        if 'id' in need:
            EXPANSIONS.setdefault(name, {})[need['id']] = added
        base = dict(systems[params['base']])
        if params.get('isolate_pf2', True) and added:
            base, query, extra = prf.isolated_query(base, need['q'], added)
            return search(base, {**need, 'q': query, 'extra_params': extra}, rows)
        return search(base, {**need, 'q': query}, rows)
    return search(params, need, rows)


def update_qrels(need_id: str, docs: list):
    path = os.path.join(HERE, 'qrels', f'{need_id}.csv')
    rows = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8') as file:
            rows = {row['id']: row for row in csv.DictReader(file)}
    for doc in docs:
        rows.setdefault(doc['id'], {'id': doc['id'], 'title': doc['title'], 'relevant': '',
                                    'snippet': doc['snippet']})
    with open(path, 'w', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=['id', 'title', 'relevant', 'snippet'])
        writer.writeheader()
        writer.writerows(rows.values())
    return sum(1 for row in rows.values() if row['relevant'] == '')


if __name__ == '__main__':
    with open(os.path.join(HERE, 'queries.json'), encoding='utf-8') as file:
        config = json.load(file)
    os.makedirs(os.path.join(HERE, 'results'), exist_ok=True)
    os.makedirs(os.path.join(HERE, 'qrels'), exist_ok=True)

    chosen = sys.argv[1:] or list(config['systems'])
    retrieved = {need['id']: [] for need in config['needs']}
    for system in chosen:
        results = {}
        for need in config['needs']:
            docs = run(config['systems'], system, need)
            results[need['id']] = [doc['id'] for doc in docs]
            retrieved[need['id']] += docs
        with open(os.path.join(HERE, 'results', f'{system}.json'), 'w', encoding='utf-8') as file:
            json.dump(results, file, indent=2)
        print(f'{system}: {len(results)} needs -> results/{system}.json')
        if system in EXPANSIONS:
            os.makedirs(os.path.join(HERE, 'results', 'expansions'), exist_ok=True)
            with open(os.path.join(HERE, 'results', 'expansions', f'{system}.json'), 'w', encoding='utf-8') as file:
                json.dump(EXPANSIONS[system], file, indent=2, ensure_ascii=False)

    for need in config['needs']:
        missing = update_qrels(need['id'], retrieved[need['id']])
        print(f'{need["id"]:4} {need["need"]:50} {missing} to judge in qrels/{need["id"]}.csv')
