"""Evaluates every system in results/ against the judgements in qrels/.

Relevant documents are those judged 1 among everything retrieved by any system (pooling),
so recall is relative to that pool.

Judgements (option --qrels):
    combined (default) - the human judgement of a document (qrels/N*.csv) when there is one,
                         otherwise the LLM judgement (qrels/llm.csv, made by llm_judge.py, slide 18)
    human              - only the human judgements (a document nobody judged counts as not relevant)
    llm                - only the LLM judgements

Condensed lists (option --condensed, Sakai 2007): the rankings of results/deep/ (top 50, written by
condensed.py) lose their unjudged documents before the first 10 are evaluated, so a setup is not
penalized for the documents nobody judged. Every output then goes to results/condensed/.

Figures are named after the families of queries.json, whose keys carry the number of the slide of
the course slides "Information Retrieval Pipelines" (e.g. pr_s13_cross_encoder.png for slide 13).

Outputs:
    results/metrics.csv          - P@10, AP and nDCG@10 per need and system; means per system
    results/significance.csv     - paired randomization test of the AP of each system against REFERENCE
    results/judgements.csv       - relevance of the top 10 of each system and need, in rank order,
                                   e.g. RNRrnNRNNN: R/N judged by people, r/n by the LLM, ? not judged
    results/llm_agreement.json, llm_disagreements.csv - Cohen's kappa between people and the LLM
    results/precision_recall.png - interpolated precision-recall curves of the main systems (OVERVIEW)
    results/precision_recall_by_type.png, ap_per_need.png - the same systems by document type and need
    results/pr_<family>.png      - precision-recall curves of each family of GROUPS (explorations, ablations)
    results/ap_heatmap.png       - AP of every system on every need
"""
import argparse
import csv
import json
import math
import os
import random

import llm_judge

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = 10
RECALL_LEVELS = [i / 10 for i in range(11)]
REFERENCE = 'boosted'          # every other system is tested against this one
PERMUTATIONS = 10000
# Identity of each system in the figures: label, and color and marker inside each figure.
# The reference (boosted) is always dark gray; each exploration keeps its color in the overview
# figure, and its variants take further slots of the categorical palette (validated per figure).
LABELS = {}  # filled from the families of queries.json
REFERENCE_STYLE = ('#3d3d3a', 's')
BLUE, ORANGE, AQUA, YELLOW, MAGENTA, GREEN, VIOLET, RED = (
    '#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647')
OVERVIEW = {'simple': ('#a3a29d', 'o'), 'boosted': REFERENCE_STYLE, 'semantic': (BLUE, 'D'), 'hybrid': (ORANGE, 'P'),
            'rerank_fused': (AQUA, 'X'), 'prf': (YELLOW, 'v'), 'synonyms': (MAGENTA, '*')}
GROUPS = {  # one figure per family of queries.json (the key carries the slide number)
    's01_bm25': {'schemaless': (RED, '^'), 'simple': ('#a3a29d', 'o'), 'boosted': REFERENCE_STYLE},
    's01_bm25_ablation': {'boosted': REFERENCE_STYLE, 'boosted_no_filter': (GREEN, 'v'),
                          'boosted_no_weights': (VIOLET, '<'), 'boosted_no_proximity': (RED, '>')},
    's02_query_reformulation': {'boosted': REFERENCE_STYLE, 'synonyms': (MAGENTA, '*'), 'synonyms_full': (GREEN, 'v'),
                                'synonyms_raw': (RED, '^')},
    's03_prf': {'boosted': REFERENCE_STYLE, 'prf': (YELLOW, 'v'), 'prf_docs5': (GREEN, '<'),
                'prf_terms20': (VIOLET, '>'), 'prf_raw': (RED, '^')},
    's07_s08_dense': {'boosted': REFERENCE_STYLE, 'semantic': (BLUE, 'D'), 'semantic_summary': (GREEN, 'v'),
                      'semantic_mean': (VIOLET, '<'), 'semantic_sum': (RED, '>'), 'semantic_keywords': (YELLOW, 'h')},
    's11_hybrid': {'boosted': REFERENCE_STYLE, 'semantic': (BLUE, 'D'), 'hybrid_summary': (VIOLET, '<'),
                   'hybrid': (ORANGE, 'P')},
    's13_cross_encoder': {'boosted': REFERENCE_STYLE, 'rerank_fused': (AQUA, 'X'), 'rerank': (GREEN, 'v'),
                          'rerank_fused05': (YELLOW, 'h'), 'rerank_d20': (RED, '>'), 'rerank_hybrid': (VIOLET, '<'),
                          'rerank_synonyms': (MAGENTA, '*'), 'rerank_l12': (BLUE, 'D')},
}
# Rows of the heat map, in the order of the results table of the report (lexical, dense, hybrid,
# thesaurus, PRF, re-ranking); systems missing here are added at the end.
HEATMAP_ORDER = ['schemaless', 'simple', 'boosted', 'boosted_no_filter', 'boosted_no_weights', 'boosted_no_proximity',
                 'semantic_summary', 'semantic', 'semantic_mean', 'semantic_sum', 'semantic_keywords',
                 'hybrid', 'hybrid_summary', 'synonyms', 'synonyms_full', 'synonyms_raw',
                 'prf', 'prf_docs5', 'prf_terms20', 'prf_raw', 'rerank_fused', 'rerank_fused05', 'rerank',
                 'rerank_d20', 'rerank_hybrid', 'rerank_synonyms', 'rerank_l12']
HEAT = ['#ffffff', '#cce3fd', '#84b9f3', '#338ced', '#2370cd', '#1757ac', '#0e3d7e']  # sequential, one hue
INK, MUTED, AXIS, GRID = '#0b0b0b', '#52514e', '#8a8984', '#e6e5e0'


def read_qrels(source: str = 'combined') -> tuple:
    """need -> {document id: '1' | '0' | ''}, and need -> {ids whose judgement came from the LLM}."""
    human, llm = llm_judge.read_human(), llm_judge.read_llm()
    if source == 'human':
        return human, {}
    qrels, from_llm = {}, {}
    for need, docs in human.items():
        qrels[need] = {}
        for doc_id, label in docs.items():
            if source == 'combined' and label in ('0', '1'):
                qrels[need][doc_id] = label
            else:
                qrels[need][doc_id] = llm.get(need, {}).get(doc_id, '')
                if qrels[need][doc_id]:
                    from_llm.setdefault(need, set()).add(doc_id)
    return qrels, from_llm


def average_precision(ranking: list, relevant: set) -> float:
    hits, total = 0, 0.0
    for rank, doc in enumerate(ranking, 1):
        if doc in relevant:
            hits += 1
            total += hits / rank
    return total / len(relevant) if relevant else 0.0


def ndcg(ranking: list, relevant: set, k: int = TOP) -> float:
    """Binary nDCG@k: a relevant document at rank r gains 1/log2(r+1)."""
    dcg = sum(1 / math.log2(rank + 1) for rank, doc in enumerate(ranking[:k], 1) if doc in relevant)
    ideal = sum(1 / math.log2(rank + 1) for rank in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal else 0.0


def randomization_test(a: list, b: list, permutations: int = PERMUTATIONS, seed: int = 0) -> float:
    """Two-sided paired randomization test on the mean difference of per-need scores."""
    rng = random.Random(seed)
    diffs = [x - y for x, y in zip(a, b)]
    observed = abs(sum(diffs))
    extreme = sum(abs(sum(d if rng.random() < 0.5 else -d for d in diffs)) >= observed - 1e-12
                  for _ in range(permutations))
    return (extreme + 1) / (permutations + 1)


def interpolated_curve(ranking: list, relevant: set) -> list:
    points, hits = [], 0
    for rank, doc in enumerate(ranking, 1):
        hits += doc in relevant
        points.append((hits / len(relevant) if relevant else 0.0, hits / rank))
    return [max([p for r, p in points if r >= level], default=0.0) for level in RECALL_LEVELS]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Evaluates every system of results/ against qrels/.')
    parser.add_argument('--qrels', choices=['combined', 'human', 'llm'], default='combined',
                        help='which judgements to use (default: human, and the LLM where nobody judged)')
    parser.add_argument('--condensed', action='store_true',
                        help='evaluate the deep rankings without their unjudged documents (results/condensed/)')
    args = parser.parse_args()
    source = os.path.join(HERE, 'results', 'deep' if args.condensed else '')
    out = os.path.join(HERE, 'results', 'condensed' if args.condensed else '')
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(HERE, 'queries.json'), encoding='utf-8') as file:
        config = json.load(file)
    for family in config['families'].values():
        LABELS.update(family['systems'])
    needs = [need['id'] for need in config['needs']]
    systems = [s for s in config['systems']
               if os.path.exists(os.path.join(source, f'{s}.json'))]
    for s in systems:
        LABELS.setdefault(s, s.replace('_', ' ').capitalize())
    qrels, from_llm = read_qrels(args.qrels)
    judged = sum(label in ('0', '1') for docs in qrels.values() for label in docs.values())
    by_llm = sum(len(ids) for ids in from_llm.values())
    print(f'Judgements: {args.qrels}, {judged} documents judged ({judged - by_llm} by people, {by_llm} by the LLM)')
    if llm_judge.read_llm():
        result = llm_judge.agreement(llm_judge.read_human(), llm_judge.read_llm())
        llm_judge.report(result)
        llm_judge.write_agreement(result)

    unjudged = {n: [d for d, r in qrels.get(n, {}).items() if r not in ('0', '1')] for n in needs}
    if any(unjudged.values()):
        print('Warning: unjudged documents count as not relevant:',
              ', '.join(f'{n} ({len(d)})' for n, d in unjudged.items() if d))

    def load_results(system):
        with open(os.path.join(source, f'{system}.json'), encoding='utf-8') as file:
            results = json.load(file)
        if args.condensed:
            results = {need: [d for d in ranking if qrels.get(need, {}).get(d) in ('0', '1')]
                       for need, ranking in results.items()}
        return results

    rows, curves, per_need_ap = [], {}, {}
    for system in systems:
        results = load_results(system)
        aps, ndcgs, curves[system] = [], [], []
        for need in needs:
            relevant = {d for d, r in qrels.get(need, {}).items() if r == '1'}
            ranking = results[need][:TOP]
            ap = average_precision(ranking, relevant)
            aps.append(ap)
            ndcgs.append(ndcg(ranking, relevant))
            curves[system].append(interpolated_curve(ranking, relevant))
            rows.append({'system': system, 'need': need, 'P@10': sum(d in relevant for d in ranking) / TOP,
                         'AP': ap, 'nDCG@10': ndcgs[-1]})
        per_need_ap[system] = aps
        p10s = [r['P@10'] for r in rows if r['system'] == system]
        rows.append({'system': system, 'need': 'MAP', 'P@10': sum(p10s) / len(p10s), 'AP': sum(aps) / len(aps),
                     'nDCG@10': sum(ndcgs) / len(ndcgs)})

    judgements = []
    for system in systems:
        results = load_results(system)
        for need in needs:
            marks = ''.join({'1': 'R', '0': 'N'}.get(qrels.get(need, {}).get(d), '?') for d in results[need][:TOP])
            llm_ids = from_llm.get(need, set())
            judgements.append({'system': system, 'need': need,
                               'top10': ''.join(m.lower() if d in llm_ids else m
                                                for m, d in zip(marks, results[need][:TOP]))})
    with open(os.path.join(out, 'judgements.csv'), 'w', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=['system', 'need', 'top10'])
        writer.writeheader()
        writer.writerows(judgements)
    missing = {s: sum(j['top10'].count('?') for j in judgements if j['system'] == s) for s in systems}
    if any(missing.values()):
        print('Unjudged documents in the top 10 of each system (out of '
              f'{TOP * len(needs)}): ' + ', '.join(f'{s} {m}' for s, m in missing.items() if m))

    with open(os.path.join(out, 'metrics.csv'), 'w', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=['system', 'need', 'P@10', 'AP', 'nDCG@10'])
        writer.writeheader()
        writer.writerows(rows)

    if REFERENCE in per_need_ap:
        tests = []
        for system in systems:
            if system == REFERENCE:
                continue
            a, b = per_need_ap[system], per_need_ap[REFERENCE]
            tests.append({'system': system, 'reference': REFERENCE,
                          'MAP difference': sum(x - y for x, y in zip(a, b)) / len(a),
                          'needs better': sum(x > y for x, y in zip(a, b)),
                          'needs worse': sum(x < y for x, y in zip(a, b)),
                          'p-value': randomization_test(a, b)})
        with open(os.path.join(out, 'significance.csv'), 'w', newline='', encoding='utf-8') as file:
            writer = csv.DictWriter(file, fieldnames=list(tests[0]) if tests else ['system'])
            writer.writeheader()
            writer.writerows(tests)

    width = max(len(s) for s in systems) + 2
    print(f'{"AP":6}' + ''.join(f'{s:>{width}}' for s in systems))
    for need in needs + ['MAP']:
        print(f'{need:6}' + ''.join(f'{next(r["AP"] for r in rows if r["system"] == s and r["need"] == need):>{width}.3f}'
                                    for s in systems))
    for metric in ('P@10', 'nDCG@10'):
        print(f'{metric:6}' + ''.join(f'{next(r[metric] for r in rows if r["system"] == s and r["need"] == "MAP"):>{width}.3f}'
                                      for s in systems))
    if REFERENCE in per_need_ap:
        print(f'\nPaired randomization test of AP against {REFERENCE} ({PERMUTATIONS} permutations):')
        for t in tests:
            print(f'  {t["system"]:{width}} diff {t["MAP difference"]:+.3f}  better/worse '
                  f'{t["needs better"]}/{t["needs worse"]}  p = {t["p-value"]:.3f}')

    plt.rcParams.update({'font.size': 9, 'axes.edgecolor': AXIS, 'axes.labelcolor': INK,
                         'xtick.color': MUTED, 'ytick.color': MUTED, 'axes.spines.top': False,
                         'axes.spines.right': False})

    def mean_curve(per_need):
        return [sum(c[i] for c in per_need) / len(per_need) for i in range(len(RECALL_LEVELS))]

    def draw_curves(ax, styles):
        for system, (color, marker) in styles.items():
            ax.plot(RECALL_LEVELS, mean_curve(curves[system]), color=color, linewidth=2,
                    marker=marker, markersize=5, label=LABELS[system],
                    markeredgecolor='white', markeredgewidth=0.8, zorder=3 if color != REFERENCE_STYLE[0] else 2)
        ax.set_ylim(0, 1.05)
        ax.set_xlim(-0.02, 1.02)
        ax.grid(axis='y', color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)

    def available(styles):
        return {s: style for s, style in styles.items() if s in curves}

    def pr_figure(styles, path, size=(4.2, 3.2)):
        fig, ax = plt.subplots(figsize=size)
        draw_curves(ax, styles)
        ax.set_xlabel('Recall')
        ax.set_ylabel('Interpolated precision')
        ax.legend(frameon=False, fontsize=7.5)
        fig.tight_layout()
        fig.savefig(os.path.join(out, path), dpi=200)
        plt.close(fig)

    overview = available(OVERVIEW)
    pr_figure(overview, 'precision_recall.png', (4.6, 3.4))
    for group, styles in GROUPS.items():
        if len(available(styles)) > 1:
            pr_figure(available(styles), f'pr_{group}.png')

    # Average curve by document type
    types = {need['id']: need['type'] for need in config['needs']}
    order = ['race', 'driver', 'team', 'circuit']
    fig, axes = plt.subplots(1, 4, figsize=(10, 2.6), sharey=True)
    all_curves = curves
    for ax, doc_type in zip(axes, order):
        idx = [i for i, n in enumerate(needs) if types[n] == doc_type]
        curves = {s: [c[i] for i in idx] for s, c in all_curves.items()}
        draw_curves(ax, overview)
        ax.set_title(f'{doc_type.capitalize()}s ({", ".join(needs[i] for i in idx)})'
                     if len(idx) <= 3 else f'{doc_type.capitalize()}s (N1–N6)', fontsize=9, color=INK)
        ax.set_xlabel('Recall')
    curves = all_curves
    axes[0].set_ylabel('Interpolated precision')
    axes[0].legend(frameon=False, loc='lower left', fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(out, 'precision_recall_by_type.png'), dpi=200)
    plt.close(fig)

    def ap_of(system, need):
        return next(r['AP'] for r in rows if r['system'] == system and r['need'] == need)

    # AP of each need, main systems
    fig, ax = plt.subplots(figsize=(7.2, 2.4))
    width = 0.84 / len(overview)
    for k, (system, (color, _)) in enumerate(overview.items()):
        offset = (k - (len(overview) - 1) / 2) * width
        ax.bar([i + offset for i in range(len(needs))], [ap_of(system, n) for n in needs], width * 0.85,
               color=color, label=LABELS[system])
    ax.set_xticks(range(len(needs)), needs, fontsize=8)
    ax.set_ylabel('Average precision')
    ax.set_ylim(0, 1)
    ax.grid(axis='y', color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.legend(frameon=False, ncol=4, loc='upper left', fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(out, 'ap_per_need.png'), dpi=200)
    plt.close(fig)

    # AP of every system on every need (sequential scale, values written in each cell)
    from matplotlib.colors import LinearSegmentedColormap
    columns = needs + ['MAP']
    rows_order = [s for s in HEATMAP_ORDER if s in systems] + [s for s in systems if s not in HEATMAP_ORDER]
    matrix = [[ap_of(s, c) for c in columns] for s in rows_order]
    fig, ax = plt.subplots(figsize=(7.2, 0.26 * len(rows_order) + 0.8))
    ax.imshow(matrix, cmap=LinearSegmentedColormap.from_list('ap', HEAT), vmin=0, vmax=1, aspect='auto')
    for i, values in enumerate(matrix):
        for j, value in enumerate(values):
            ax.text(j, i, f'{value:.2f}', ha='center', va='center', fontsize=6.5,
                    color='white' if value > 0.55 else INK, fontweight='bold' if j == len(needs) else 'normal')
    ax.axvline(len(needs) - 0.5, color='white', linewidth=3)
    ax.set_xticks(range(len(columns)), columns, fontsize=7.5)
    ax.set_yticks(range(len(rows_order)), [LABELS[s] for s in rows_order], fontsize=7.5)
    ax.tick_params(length=0)
    ax.xaxis.tick_top()
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.tight_layout()
    fig.savefig(os.path.join(out, 'ap_heatmap.png'), dpi=200)
    plt.close(fig)
    print(f'-> {os.path.relpath(out, HERE)}/: metrics.csv, significance.csv, judgements.csv, precision_recall.png, '
          'precision_recall_by_type.png, ap_per_need.png, ap_heatmap.png, pr_<family>.png')
