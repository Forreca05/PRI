"""Semantic and hybrid retrieval over the passage index (core f1_passages).

Slides 7 (dense retrieval with a bi-encoder), 8 (multi-vector documents: one vector per passage,
grouped by document) and 11 (hybrid retrieval) of the course slides "Information Retrieval Pipelines".

semantic: the natural-language version of the need (q_nl) is encoded with the same model as the
          passages, Solr returns the nearest passages ({!knn}), restricted to the type of the need,
          and the scores of the passages of each document are combined into one (AGGREGATIONS):
          max (best passage, the default), mean, or the sum of the three best passages.
hybrid:   the ranking of a lexical system and the semantic ranking are merged with Reciprocal Rank
          Fusion, score(d) = sum over the rankings of 1 / (k + rank of d), with k = RRF_K by default.
"""
import json
import urllib.parse
import urllib.request

SOLR = 'http://localhost:8983/solr/{core}/select'
MODEL = 'sentence-transformers/all-MiniLM-L6-v2'
RRF_K = 60
_model = None


def encode(text: str) -> list:
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(MODEL)
    return _model.encode(text, normalize_embeddings=True).tolist()


def knn_passages(text: str, doc_type: str = None, section: str = None, passages: int = 300,
                 core: str = 'f1_passages') -> list:
    """Nearest passages to the query. Filters are applied before the search (pre-filtering)."""
    vector = '[' + ','.join(f'{x:.6f}' for x in encode(text)) + ']'
    params = [('q', f'{{!knn f=vector topK={passages}}}{vector}'), ('rows', passages),
              ('fl', 'id,parent_id,title,section,text,score')]
    if doc_type:
        params.append(('fq', f'type:{doc_type}'))
    if section:
        params.append(('fq', f'section:{section}'))
    # POST: the vector is too long for a URL
    request = urllib.request.Request(SOLR.format(core=core), data=urllib.parse.urlencode(params).encode(),
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
    with urllib.request.urlopen(request) as response:
        return json.load(response)['response']['docs']


AGGREGATIONS = {
    'max': lambda scores: scores[0],
    'mean': lambda scores: sum(scores) / len(scores),
    'sum3': lambda scores: sum(scores[:3]),
}


def semantic_search(text: str, doc_type: str = None, section: str = None, rows: int = 10,
                    aggregation: str = 'max') -> list:
    """Documents ranked by the combined score of their retrieved passages: [{id, title, score, snippet}].
    The snippet is the best passage of the document."""
    passages = {}
    for passage in knn_passages(text, doc_type, section):  # in decreasing order of score
        passages.setdefault(passage['parent_id'], []).append(passage)
    docs = []
    for parent, found in passages.items():
        best = found[0]
        docs.append({'id': parent, 'title': best['title'],
                     'score': AGGREGATIONS[aggregation]([p['score'] for p in found]),
                     'snippet': f'[{best["section"]}] {best["text"][:400]}',
                     'section': best['section'], 'passage': best['text']})
    return sorted(docs, key=lambda d: -d['score'])[:rows]


def rrf(rankings: list, rows: int = 10, k: int = RRF_K) -> list:
    """Reciprocal Rank Fusion of several rankings of documents ({id, ...})."""
    scores, docs = {}, {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking, 1):
            scores[doc['id']] = scores.get(doc['id'], 0.0) + 1 / (k + rank)
            docs.setdefault(doc['id'], doc)
    order = sorted(scores, key=lambda d: -scores[d])[:rows]
    return [{**docs[d], 'score': scores[d]} for d in order]
