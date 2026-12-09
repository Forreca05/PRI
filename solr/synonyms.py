"""Query expansion with a domain thesaurus (individual exploration of Emilie Kernivinen).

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

The added expressions get the boost `weight`, so that with weight < 1 the words chosen by hand
for the need still count more than their synonyms.
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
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


def expand(query: str, weight: float = 0.5, groups: dict = None) -> tuple:
    """The query with the synonyms of its expressions appended, and the added expressions."""
    groups = groups if groups is not None else load()
    present, added = set(), []

    def add(expression: str):
        if expression.lower() not in present:
            present.add(expression.lower())
            added.append(expression)

    clauses = []
    for match in CLAUSE.finditer(query):
        phrase, slop, _, term = match.groups()
        text = (phrase or term.split('^')[0]).lower()
        clauses.append((text, slop or ''))
        present.add(quote(text, slop or '').lower())
    for text, slop in clauses:
        for alternative in sorted(groups.get(text, ())):
            add(quote(alternative))
        words = text.split()
        if len(words) > 1:  # replace one word of the phrase at a time
            for i, word in enumerate(words):
                for alternative in sorted(groups.get(word, ())):
                    add(quote(' '.join(words[:i] + [alternative] + words[i + 1:]), slop))
    boost = '' if weight == 1 else f'^{weight}'
    return query + ''.join(f' {expression}{boost}' for expression in added), added
