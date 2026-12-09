"""Reranking with a cross-encoder (individual exploration of João Marques).

Slide 13 of the course slides "Information Retrieval Pipelines": cross-encoder re-ranking.

The bi-encoder of semantic.py encodes the query and each passage separately, so a passage is
retrieved if its vector is close to the vector of the query. A cross-encoder reads the query and
the passage together, in a single input, and returns a relevance score: it can check that every
part of the need is present ("rain" AND "surprising result"), but it is too slow to run on the
whole collection. It is therefore applied only to the top DEPTH documents of another system:

    1. the base system retrieves its top `depth` documents;
    2. every passage of those documents (from the core f1_passages) is scored against the
       natural-language query (q_nl), with the title of its document in front, as in embed.py;
    3. each document gets the score of its best passage (max) and the candidates are reordered.

Documents below `depth` are not reranked, so with depth = 10 the top 10 only changes order.
"""
import json
import urllib.parse
import urllib.request

SOLR = 'http://localhost:8983/solr/{core}/select'
MODEL = 'cross-encoder/ms-marco-MiniLM-L6-v2'
_model = None
_cache = {}  # (query, document id) -> (score, section, text) of its best passage; variants share it


def score_pairs(query: str, texts: list) -> list:
    global _model
    if _model is None:
        from sentence_transformers import CrossEncoder
        _model = CrossEncoder(MODEL)
    return _model.predict([(query, text) for text in texts], batch_size=64).tolist()


def passages_of(doc_ids: list, core: str = 'f1_passages') -> list:
    """Every passage of the given documents: [{parent_id, title, section, text}]."""
    params = {'q': '*:*', 'fq': '{!terms f=parent_id}' + ','.join(doc_ids), 'rows': 100000,
              'fl': 'parent_id,title,section,text'}
    request = urllib.request.Request(SOLR.format(core=core), data=urllib.parse.urlencode(params).encode(),
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
    with urllib.request.urlopen(request) as response:
        return json.load(response)['response']['docs']


def rerank(query: str, candidates: list, rows: int = 10) -> list:
    """Reorders the candidate documents ({id, title, ...}) by the cross-encoder score of their best passage."""
    if not candidates:
        return []
    todo = [doc['id'] for doc in candidates if (query, doc['id']) not in _cache]
    if todo:
        found = passages_of(todo)
        scores = score_pairs(query, [f'{p["title"]}. {p["text"]}' for p in found])
        best = {}
        for passage, score in zip(found, scores):
            doc_id = passage['parent_id']
            if doc_id not in best or score > best[doc_id][0]:
                best[doc_id] = (score, passage['section'], passage['text'])
        _cache.update({(query, doc_id): value for doc_id, value in best.items()})
    best = {doc['id']: _cache[(query, doc['id'])] for doc in candidates if (query, doc['id']) in _cache}
    reranked = []
    for doc in candidates:
        if doc['id'] in best:
            score, section, text = best[doc['id']]
            reranked.append({**doc, 'score': score, 'snippet': f'[{section}] {text[:400]}',
                             'section': section, 'passage': text})
    reranked.sort(key=lambda d: -d['score'])
    return reranked[:rows]
