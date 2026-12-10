"""Query expansion with a domain thesaurus.

Slide 2 of the course slides "Information Retrieval Pipelines": query reformulation, where the
"Rewrite" step takes its new words from a thesaurus (synonyms.txt), before the usual BM25 search.

Pseudo-relevance feedback (prf.py) learns new query words from the collection; here they come from
knowledge of the domain instead. synonyms.txt groups expressions that Wikipedia uses for the same
idea in motor racing ("shunt" for a crash, "administration" for bankruptcy, "team-mate" for
teammate). Each expression of the keyword query that belongs to a group brings the other members of
the group, as Solr's SynonymGraphFilter does at query time:

    - a term or a quoted phrase that is itself in a group adds the other members of that group;
    - inside a quoted phrase, each word that is in a group of single words gives new phrases with
      that word replaced, keeping the slop ("collided with his teammate"~4 also matches
      "crashed with his team-mate"~4 in two steps, one word at a time).

Two options control how much the added expressions weigh (all on by default; off = the first
version of this exploration, kept as the ablation `synonyms_raw` in queries.json):

    dedupe     an alternative that the analyzer (Porter stemmer) reduces to the same stems as an
               expression of the query adds nothing but extra weight to words already there
               ("injuries" for "injury", "fatally" for "fatal", "pit-stop" for "pit stop"): skip it.
    normalize  the n alternatives of one expression of the query share its expansion weight: each
               gets weight / sqrt(n), between no normalization and the sum-normalized boosts of
               RM3 (weight / n, prf.py). Without it, the seven synonyms of "rain" together weigh
               3.5 times as much as the word "rain" itself; with weight / n, the many phrase
               variants of N4 become too weak to matter.

The expansion runs in a separate clause, without the pf2 proximity bonus (prf.isolated_query). With
weight < 1 this changes nothing, since eDisMax already leaves boosted terms out of pf2; with
weight = 1 it keeps two unrelated synonyms that are next to each other in the query from being
rewarded as a phrase.
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
NORM_POWER = 0.5  # each of the n alternatives of an expression gets weight / n ** NORM_POWER
CLAUSE = re.compile(r'"([^"]+)"(~\d+)?(\^[\d.]+)?|(\S+)')


def load(path: str = os.path.join(HERE, 'synonyms.txt')) -> dict:
    """expression -> set of its equivalent expressions."""
    groups = {}
    with open(path, encoding='utf-8') as file:
        for line in file:
            line = line.split('#')[0].strip()
            if not line:
                continue
            members = [m.strip().lower() for m in line.split(',') if m.strip()]
            for member in members:
                groups.setdefault(member, set()).update(m for m in members if m != member)
    return groups


def quote(expression: str, slop: str = '') -> str:
    return f'"{expression}"{slop}' if (' ' in expression or '-' in expression or slop) else expression


def _stems(text: str) -> tuple:
    import prf  # Solr's own analyzer (f1_text), only needed with dedupe
    return tuple(stem for stem, _ in prf.analyze(text))


def expand(query: str, weight: float = 0.5, groups: dict = None, dedupe: bool = True,
           normalize: bool = True) -> tuple:
    """The query with the synonyms of its expressions appended, and the added expressions
    (each with its boost when it is not 1)."""
    groups = groups if groups is not None else load()
    clauses = []
    for match in CLAUSE.finditer(query):
        phrase, slop, _, term = match.groups()
        clauses.append(((phrase or term.split('^')[0]).lower(), slop or ''))
    present = {quote(text, slop).lower() for text, slop in clauses}
    present_stems = {_stems(text) for text, _ in clauses} if dedupe else set()

    per_clause = []  # the new expressions brought by each clause of the query
    for text, slop in clauses:
        new = []
        for alternative in sorted(groups.get(text, ())):
            new.append(quote(alternative))
        words = text.split()
        if len(words) > 1:  # replace one word of the phrase at a time
            for i, word in enumerate(words):
                for alternative in sorted(groups.get(word, ())):
                    new.append(quote(' '.join(words[:i] + [alternative] + words[i + 1:]), slop))
        kept = []
        for expression in new:
            if expression.lower() in present:
                continue
            if dedupe:
                stems = _stems(expression.split('"')[1] if '"' in expression else expression)
                if not stems or stems in present_stems:
                    continue
                present_stems.add(stems)
            present.add(expression.lower())
            kept.append(expression)
        per_clause.append(kept)

    added = []
    for kept in per_clause:
        boost = weight / (len(kept) ** NORM_POWER) if normalize and kept else weight
        suffix = '' if boost == 1 else f'^{round(boost, 4)}'
        added += [f'{expression}{suffix}' for expression in kept]
    return query + ''.join(f' {expression}' for expression in added), added
