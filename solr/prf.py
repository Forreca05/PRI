"""Pseudo-relevance feedback (individual exploration of José Ferreira).

Slide 3 of the course slides "Information Retrieval Pipelines": BM25 first pass -> top documents
assumed relevant -> expanded query (query + top terms) -> BM25 second pass.

The keyword queries miss documents that describe the need with other words. Pseudo-relevance
feedback takes those words from the collection itself: the top documents of a first search are
assumed to be relevant, and the terms that are characteristic of them are added to the query
(RM3-style expansion over Rocchio TF-IDF term selection):

    1. the base system retrieves its top `docs` documents with their first-pass BM25 scores;
    2. their text fields are analyzed by Solr with the same analyzer as the index (f1_text),
       yielding Porter stems paired with their surface forms;
    3. a candidate stem must appear in at least `min_docs` feedback documents, not already be in
       the query, not belong to the structured entity stoplist (drivers, teams, circuits,
       locations, nationalities, months) when `exclude_entities=True`, and have
       0 < df(t) <= max_df * N within the active document type (`type_idf=True`);
    4. score(t) = sum over feedback documents d of (score_d / max_score) * (tf_w(t, d) / |d|_w)
       * log(N / df(t)), where tf_w and |d|_w weight each section by its schema boost;
    5. the `terms` best terms are added with boost weight * score / sum(top scores) (`rm3_norm=True`)
       or weight * score / best_score (`rm3_norm=False`), isolated from `pf2` bigram proximity
       boosts in the second-pass eDisMax query so added terms do not form spurious phrases.
"""
import json
import math
import re
import urllib.parse
import urllib.request
from collections import Counter

SOLR = 'http://localhost:8983/solr/f1'
TEXT_FIELDS = ['summary', 'background', 'qualifying', 'race', 'post_race', 'other',
               'biography', 'history', 'layout', 'events']
FIELD_WEIGHTS = {
    'summary': 3.0, 'qualifying': 2.0, 'race': 2.0, 'post_race': 2.0,
    'biography': 2.0, 'history': 2.0, 'background': 1.0, 'other': 1.0,
    'layout': 1.0, 'events': 1.0,
}
FIELD_SEP = 'zzfieldsepzz'
ENTITY_FIELDS = ('drivers', 'teams', 'names', 'locality', 'country', 'nationality', 'grands_prix')
GENERIC_NOUNS = (
    'racing race races motor motorsport motorsports formula car cars '
    'circuit circuits speedway raceway course track oval street road park'
)
MONTHS = 'january february march april may june july august september october november december'
WORD = re.compile(r'^[a-z]{3,}$')
STEM_RE = re.compile(r'^[a-z]{2,}$')
_analyzed = {}
_df_cache = {}
_n_cache = {}
_entity_stems = None


def post(path: str, params) -> dict:
    data = urllib.parse.urlencode(params, doseq=True).encode()
    request = urllib.request.Request(f'{SOLR}/{path}', data=data,
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
    with urllib.request.urlopen(request) as response:
        return json.load(response)


def analyze(text: str) -> list:
    """(stem, surface form) of every token of text, as f1_text indexes it (one per position)."""
    data = post('analysis/field', {'analysis.fieldtype': 'f1_text', 'analysis.fieldvalue': text, 'wt': 'json'})
    stages = data['analysis']['field_types']['f1_text']['index']
    tokens, seen = [], set()
    for token in stages[-1]:  # output of the last filter (Porter stemmer)
        if token['position'] in seen:  # accent folding keeps the original token at the same position
            continue
        seen.add(token['position'])
        surface = text[token['start']:token['end']].lower().removesuffix("'s").removesuffix('’s')
        tokens.append((token['text'], surface))
    return tokens


def document_tokens(doc_id: str) -> dict:
    """{field: [(stem, surface), ...]} for every non-empty text field of doc_id, cached."""
    if doc_id not in _analyzed:
        doc = post('select', {'q': f'id:"{doc_id}"', 'fl': ','.join(TEXT_FIELDS), 'rows': 1})['response']['docs'][0]
        present = [(f, doc[f]) for f in TEXT_FIELDS if doc.get(f)]
        by_field = {}
        if present:
            tokens = analyze(f'\n {FIELD_SEP} \n'.join(text for _, text in present))
            idx, bucket = 0, []
            for stem, surface in tokens:
                if stem == FIELD_SEP:
                    by_field[present[idx][0]] = bucket
                    idx += 1
                    bucket = []
                else:
                    bucket.append((stem, surface))
            if idx < len(present):
                by_field[present[idx][0]] = bucket
        _analyzed[doc_id] = by_field
    return _analyzed[doc_id]


def document_frequencies(stems: list, doc_type: str | None = None) -> tuple:
    """df of each stem in all_text (optionally scoped to doc_type), and the document count."""
    cache = _df_cache.setdefault(doc_type, {})
    clean = [s for s in stems if "'" not in s]
    missing = [s for s in clean if s not in cache]
    if doc_type is None:
        if doc_type not in _n_cache:
            _n_cache[doc_type] = post('select', {'q': '*:*', 'rows': 0})['response']['numFound']
        for start in range(0, len(missing), 200):
            chunk = missing[start:start + 200]
            fl = [f"t{i}:docfreq(all_text,'{s}')" for i, s in enumerate(chunk)]
            doc = post('select', {'q': '*:*', 'rows': 1, 'fl': ','.join(fl)})['response']['docs'][0]
            cache.update({s: doc[f't{i}'] for i, s in enumerate(chunk)})
    else:
        if doc_type not in _n_cache and not missing:
            _n_cache[doc_type] = post('select', {'q': f'type:{doc_type}', 'rows': 0})['response']['numFound']
        for start in range(0, len(missing), 100):
            chunk = missing[start:start + 100]
            data = post('select', {
                'q': f'type:{doc_type}',
                'rows': 0,
                'facet': 'true',
                'wt': 'json',
                'facet.query': [f'{{!term f=all_text}}{s}' for s in chunk],
            })
            _n_cache[doc_type] = data['response']['numFound']
            facets = data['facet_counts']['facet_queries']
            cache.update({s: facets[f'{{!term f=all_text}}{s}'] for s in chunk})
    n = _n_cache[doc_type]
    return {s: cache[s] for s in clean if s in cache}, n


def entity_stems() -> set:
    """Stems of driver, team, circuit, location, nationality, and month names to avoid entity drift."""
    global _entity_stems
    if _entity_stems is not None:
        return _entity_stems
    docs = post('select', {'q': '*:*', 'rows': 3000, 'fl': 'type,title,' + ','.join(ENTITY_FIELDS),
                           'wt': 'json'})['response']['docs']
    values = set()
    for doc in docs:
        if doc.get('type') in ('driver', 'team', 'circuit') and doc.get('title'):
            values.add(doc['title'])
        for field in ENTITY_FIELDS:
            val = doc.get(field)
            if isinstance(val, str):
                values.add(val)
            elif isinstance(val, list):
                values.update(val)
    unique = sorted(values)
    stems = {stem for stem, _ in analyze(MONTHS)}
    for start in range(0, len(unique), 200):
        stems.update(stem for stem, _ in analyze(' '.join(unique[start:start + 200])))
    stems -= {stem for stem, _ in analyze(GENERIC_NOUNS)}
    _entity_stems = stems
    return _entity_stems


def expansion_terms(query: str, feedback: list, terms: int = 10, min_docs: int = 3,
                    weight: float = 0.5, doc_type: str | None = None, type_idf: bool = True,
                    max_df: float = 0.35, exclude_entities: bool = True,
                    score_weighted: bool = True, field_weighted: bool = True,
                    rm3_norm: bool = True) -> list:
    """[(surface form, boost)] of the best expansion terms for the query."""
    in_query = {stem for stem, _ in analyze(query)}
    blocked = entity_stems() if exclude_entities else set()
    max_score = max((d.get('score', 1.0) for d in feedback if isinstance(d, dict)), default=1.0) or 1.0
    weights, docs_with, surfaces = Counter(), Counter(), {}
    for item in feedback:
        doc_id = item['id'] if isinstance(item, dict) else item
        doc_w = (item.get('score', max_score) / max_score) if (score_weighted and isinstance(item, dict)) else 1.0
        by_field = document_tokens(doc_id)
        sec_tf, total_len = Counter(), 0.0
        for field, tokens in by_field.items():
            fw = FIELD_WEIGHTS.get(field, 1.0) if field_weighted else 1.0
            total_len += fw * len(tokens)
            for stem, surface in tokens:
                surfaces.setdefault(stem, Counter())[surface] += 1
                sec_tf[stem] += fw
        if total_len > 0:
            for stem, wtf in sec_tf.items():
                weights[stem] += doc_w * (wtf / total_len)
                docs_with[stem] += 1
    candidates = [s for s in weights
                  if docs_with[s] >= min_docs and s not in in_query and s not in blocked and STEM_RE.match(s)
                  and WORD.match(surfaces[s].most_common(1)[0][0])]
    scope = doc_type if type_idf else None
    df, n = document_frequencies(candidates, scope)
    scored = sorted(
        ((weights[s] * math.log(n / df[s]), s) for s in candidates if 0 < df.get(s, 0) <= max_df * n),
        reverse=True,
    )[:terms]
    if not scored:
        return []
    denom = sum(score for score, _ in scored) if rm3_norm else scored[0][0]
    digits = 3 if rm3_norm else 2
    return [(surfaces[stem].most_common(1)[0][0], round(weight * score / denom, digits)) for score, stem in scored]


def isolated_query(settings: dict, q0: str, expansion: list) -> tuple:
    """Build a two-clause Lucene query so pf2 proximity boosts apply only to q0, not expansion terms."""
    params = dict(settings)
    if not expansion:
        return params, q0, []
    params.pop('defType', None)
    q0_clause = '{!edismax qf=$qf pf2=$pf2 ps2=$ps2 v=$q0}' if 'pf2' in params else '{!edismax qf=$qf v=$q0}'
    q = f'_query_:"{q0_clause}" _query_:"{{!edismax qf=$qf pf2=\'\' v=$q_exp}}"'
    return params, q, [('q0', q0), ('q_exp', ' '.join(expansion))]


def expand(query: str, feedback: list, **options) -> tuple:
    """The query with the expansion terms appended, and the terms."""
    added = expansion_terms(query, feedback, **options)
    return query + ' ' + ' '.join(f'{term}^{boost}' for term, boost in added), added
