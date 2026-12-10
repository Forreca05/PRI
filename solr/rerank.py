"""Reranking with a cross-encoder.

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

    4. optionally (`fusion`), the cross-encoder ranking is combined with the first-stage ranking,
       so that a document the lexical search was confident about is not thrown away because of
       one misread passage:
         "rrf"          Reciprocal Rank Fusion of the two rankings (as in hybrid retrieval);
         "interpolate"  alpha * CE + (1 - alpha) * first-stage score, both min-max normalized
                        over the candidates.
"""
import json
import urllib.parse
import urllib.request

SOLR = 'http://localhost:8983/solr/{core}/select'
MODEL = 'cross-encoder/ms-marco-MiniLM-L6-v2'
RRF_K = 60
_models = {}
_cache = {}  # (model, query, document id) -> (score, section, text) of its best passage; variants share it


def score_pairs(query: str, texts: list, model: str = MODEL) -> list:
    if model not in _models:
        from sentence_transformers import CrossEncoder
        _models[model] = CrossEncoder(model)
    return _models[model].predict([(query, text) for text in texts], batch_size=64).tolist()


def _normalized(values: dict) -> dict:
    low, high = min(values.values()), max(values.values())
    return {k: (v - low) / (high - low) if high > low else 0.0 for k, v in values.items()}


def fuse(candidates: list, reranked: list, fusion: str, alpha: float = 0.5, k: int = RRF_K) -> list:
    """Combines the first-stage order (candidates) with the cross-encoder order (reranked)."""
    if fusion == 'rrf':
        scores = {}
        for ranking in (candidates, reranked):
            for rank, doc in enumerate(ranking, 1):
                scores[doc['id']] = scores.get(doc['id'], 0.0) + 1 / (k + rank)
    elif fusion == 'interpolate':
        first = _normalized({doc['id']: doc['score'] for doc in candidates})
        second = _normalized({doc['id']: doc['score'] for doc in reranked})
        scores = {d: alpha * second[d] + (1 - alpha) * first.get(d, 0.0) for d in second}
    else:
        raise ValueError(f'unknown fusion {fusion}')
    by_id = {doc['id']: doc for doc in reranked}
    return sorted(({**by_id[d], 'ce_score': by_id[d]['score'], 'score': s} for d, s in scores.items() if d in by_id),
                  key=lambda doc: -doc['score'])


def passages_of(doc_ids: list, core: str = 'f1_passages') -> list:
    """Every passage of the given documents: [{parent_id, title, section, text}]."""
    params = {'q': '*:*', 'fq': '{!terms f=parent_id}' + ','.join(doc_ids), 'rows': 100000,
              'fl': 'parent_id,title,section,text'}
    request = urllib.request.Request(SOLR.format(core=core), data=urllib.parse.urlencode(params).encode(),
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
    with urllib.request.urlopen(request) as response:
        return json.load(response)['response']['docs']


def rerank(query: str, candidates: list, rows: int = 10, model: str = MODEL, fusion: str = None,
           alpha: float = 0.5) -> list:
    """Reorders the candidate documents ({id, title, score, ...}) by the cross-encoder score of their
    best passage, optionally fused with their first-stage order (fusion: None, 'rrf' or 'interpolate')."""
    if not candidates:
        return []
    todo = [doc['id'] for doc in candidates if (model, query, doc['id']) not in _cache]
    if todo:
        found = passages_of(todo)
        scores = score_pairs(query, [f'{p["title"]}. {p["text"]}' for p in found], model)
        best = {}
        for passage, score in zip(found, scores):
            doc_id = passage['parent_id']
            if doc_id not in best or score > best[doc_id][0]:
                best[doc_id] = (score, passage['section'], passage['text'])
        _cache.update({(model, query, doc_id): value for doc_id, value in best.items()})
    best = {doc['id']: _cache[(model, query, doc['id'])] for doc in candidates
            if (model, query, doc['id']) in _cache}
    reranked = []
    for doc in candidates:
        if doc['id'] in best:
            score, section, text = best[doc['id']]
            reranked.append({**doc, 'score': score, 'snippet': f'[{section}] {text[:400]}',
                             'section': section, 'passage': text})
    reranked.sort(key=lambda d: -d['score'])
    if fusion:
        reranked = fuse(candidates, reranked, fusion, alpha)
    return reranked[:rows]
