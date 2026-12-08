"""Semantic and hybrid retrieval over the passage index (core f1_passages).

semantic: the natural-language version of the need (q_nl) is encoded with the same model as the
          passages, Solr returns the nearest passages ({!knn}), restricted to the type of the need,
          and each document is scored by its best passage (max).
hybrid:   the ranking of a lexical system and the semantic ranking are merged with Reciprocal Rank
          Fusion, score(d) = sum over the rankings of 1 / (RRF_K + rank of d).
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


def semantic_search(text: str, doc_type: str = None, section: str = None, rows: int = 10) -> list:
    """Documents ranked by their best passage: [{id, title, score, snippet}]."""
    best = {}
    for passage in knn_passages(text, doc_type, section):
        parent = passage['parent_id']
        if parent not in best or passage['score'] > best[parent]['score']:
            best[parent] = {'id': parent, 'title': passage['title'], 'score': passage['score'],
                            'snippet': f'[{passage["section"]}] {passage["text"][:400]}'}
    return sorted(best.values(), key=lambda d: -d['score'])[:rows]


def rrf(rankings: list, rows: int = 10) -> list:
    """Reciprocal Rank Fusion of several rankings of documents ({id, ...})."""
    scores, docs = {}, {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking, 1):
            scores[doc['id']] = scores.get(doc['id'], 0.0) + 1 / (RRF_K + rank)
            docs.setdefault(doc['id'], doc)
    order = sorted(scores, key=lambda d: -scores[d])[:rows]
    return [{**docs[d], 'score': scores[d]} for d in order]
