"""Deep rankings for the condensed-list evaluation (Sakai, 2007).

Our judgements were made mostly on what the lexical setups returned, so the newer setups (dense,
hybrid, re-ranking) bring many documents nobody judged, which evaluate.py counts as not relevant.
The fair alternative is to remove the unjudged documents from each ranking and evaluate the first
ten that remain. For that the rankings must be deeper than ten: this script runs every system to
depth DEPTH and writes results/deep/<system>.json, without touching the qrels.

Usage:  python condensed.py [system ...]       (all systems by default; ~15 min, the re-ranking runs on CPU)
        python evaluate.py --condensed         metrics and figures in results/condensed/
"""
import json
import os
import sys

import search

HERE = os.path.dirname(os.path.abspath(__file__))
DEEP = os.path.join(HERE, 'results', 'deep')
DEPTH = 50

if __name__ == '__main__':
    with open(os.path.join(HERE, 'queries.json'), encoding='utf-8') as file:
        config = json.load(file)
    os.makedirs(DEEP, exist_ok=True)
    for system in sys.argv[1:] or list(config['systems']):
        results = {need['id']: [doc['id'] for doc in search.run(config['systems'], system, need, DEPTH)]
                   for need in config['needs']}
        with open(os.path.join(DEEP, f'{system}.json'), 'w', encoding='utf-8') as file:
            json.dump(results, file, indent=2)
        print(f'{system}: done', flush=True)
    print('Now run: python evaluate.py --condensed')
