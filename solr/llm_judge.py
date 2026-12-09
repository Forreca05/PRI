"""LLM relevance judgements, checked against the human ones.

Slide 18 of the course slides "Information Retrieval Pipelines": the pool (top 10 of every run) is
judged by an LLM, a sample of the same pairs is judged by people, and the agreement between the two
is measured with Cohen's kappa. Here the sample is every document the group has already judged by
hand (qrels/N*.csv), so the agreement is known before the LLM judgements are used.

    1. every (need, document) pair of the pool is sent to Claude with the description of the need,
       its criteria of relevance (queries.json, the same ones the group follows) and the whole text
       of the document; the answer is a JSON object {"relevant": true/false, "reason": "..."};
    2. the answers are stored in qrels/llm.csv, next to the human judgements, never over them;
    3. evaluate.py uses the human judgement of a document when there is one and the LLM judgement
       only for the documents nobody has judged yet, and reports the agreement (agreement()).

The judge is not a component of any retrieval system, so no system is judged by its own model.

Usage (from the project folder; needs `pip install anthropic` and credentials:
`ant auth login`, or the environment variable ANTHROPIC_API_KEY):
    .venv/bin/python solr/llm_judge.py --dry-run     what would be sent and its approximate size, no API calls
    .venv/bin/python solr/llm_judge.py --limit 20    judge 20 pairs, to try it
    .venv/bin/python solr/llm_judge.py               judge every pair without an LLM judgement (resumable)
    .venv/bin/python solr/llm_judge.py agreement     Cohen's kappa and the disagreements to review
    .venv/bin/python solr/llm_judge.py sample 4      4 documents per need, judged only by the LLM, for the
                                                     group to judge by hand (checks the LLM on the new runs)
"""
import argparse
import csv
import json
import os
import random
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
QRELS = os.path.join(HERE, 'qrels')
LLM_QRELS = os.path.join(QRELS, 'llm.csv')
DOCUMENTS = os.path.join(HERE, '..', 'data', 'processed', 'documents.json')
MODEL = 'claude-opus-5-5'
SECTIONS = ['summary', 'background', 'qualifying', 'race', 'post_race', 'other',
            'biography', 'history', 'layout', 'events']
FIELDS = ['need', 'id', 'relevant', 'reason', 'model']

SYSTEM = """You are a relevance assessor for an information retrieval test collection of Formula One \
documents built from English Wikipedia: race reports, driver biographies, team histories and circuit \
descriptions.

You receive one information need, its criteria of relevance, and one document. Decide whether the \
document is relevant to the need, following the criteria exactly as written: they are the same \
criteria the human assessors follow, and your judgements are compared with theirs.

- Judge only from the text of the document. Do not use what you know about Formula One to fill in \
facts the document does not state.
- Relevance is binary. A document is relevant when the text satisfies the "relevant" criterion, even \
if the relevant part is a small portion of a long document. Partial matches that fall under the \
"not relevant" criterion are not relevant.
- In "reason", write one short sentence that points to the evidence in the document (or its absence)."""

SCHEMA = {
    'type': 'object',
    'properties': {
        'relevant': {'type': 'boolean'},
        'reason': {'type': 'string'},
    },
    'required': ['relevant', 'reason'],
    'additionalProperties': False,
}


def load_config() -> dict:
    with open(os.path.join(HERE, 'queries.json'), encoding='utf-8') as file:
        return json.load(file)


def read_human() -> dict:
    """need -> {document id: '1' | '0' | ''} from qrels/N*.csv (the pool, with the human judgements)."""
    qrels = {}
    names = [n for n in os.listdir(QRELS) if n.startswith('N') and n.endswith('.csv')]
    for name in sorted(names, key=lambda n: int(n[1:-4])):  # N1, N2, ..., N13
        with open(os.path.join(QRELS, name), encoding='utf-8') as file:
            qrels[name.removesuffix('.csv')] = {row['id']: row['relevant'].strip() for row in csv.DictReader(file)}
    return qrels


def read_llm(path: str = LLM_QRELS) -> dict:
    """need -> {document id: '1' | '0'} from qrels/llm.csv."""
    qrels = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8') as file:
            for row in csv.DictReader(file):
                qrels.setdefault(row['need'], {})[row['id']] = row['relevant']
    return qrels


def read_reasons(path: str = LLM_QRELS) -> dict:
    """(need, document id) -> the reason the LLM gave."""
    if not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as file:
        return {(row['need'], row['id']): row['reason'] for row in csv.DictReader(file)}


def document_text(doc: dict) -> str:
    """The whole text of a document, one titled block per section (nothing is cut)."""
    parts = [f'Title: {doc["title"]}', f'Type: {doc["type"]}']
    for section in SECTIONS:
        if doc.get(section):
            parts.append(f'## {section.replace("_", " ").capitalize()}\n{doc[section].strip()}')
    return '\n\n'.join(parts)


def prompt(need: dict, doc: dict) -> str:
    return (f'<information_need id="{need["id"]}" document_type="{need["type"]}">\n'
            f'{need["need"]}\n'
            f'Relevant: {need["relevant"]}\n'
            f'Not relevant: {need["not_relevant"]}\n'
            f'</information_need>\n\n'
            f'<document id="{doc["id"]}">\n{document_text(doc)}\n</document>\n\n'
            f'Is this document relevant to the information need?')


def judge(client, model: str, need: dict, doc: dict) -> dict:
    """One judgement: {'relevant': '1' | '0', 'reason', 'model'}. Raises RuntimeError on a refusal."""
    response = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        system=SYSTEM,
        messages=[{'role': 'user', 'content': prompt(need, doc)}],
        output_config={'effort': 'medium', 'format': {'type': 'json_schema', 'schema': SCHEMA}},
        # if a safety classifier declines the request, the API runs it again on a fallback model
        betas=['server-side-fallback-2026-07-01'],
        fallbacks='default',
    )
    if response.stop_reason == 'refusal':
        raise RuntimeError(f'refused ({response.stop_details.category if response.stop_details else "no category"})')
    data = json.loads(next(block.text for block in response.content if block.type == 'text'))
    return {'relevant': '1' if data['relevant'] else '0', 'reason': ' '.join(data['reason'].split()),
            'model': response.model}


def pending_pairs(config: dict) -> list:
    """(need, document id) pairs of the pool that have no LLM judgement yet, need by need."""
    human, llm = read_human(), read_llm()
    return [(need, doc_id) for need in config['needs']
            for doc_id in human.get(need['id'], {}) if doc_id not in llm.get(need['id'], {})]


def run_judge(args):
    config = load_config()
    with open(DOCUMENTS, encoding='utf-8') as file:
        documents = {doc['id']: doc for doc in json.load(file)}
    pairs = pending_pairs(config)
    if args.limit:
        pairs = pairs[:args.limit]
    if not pairs:
        print('Every document of the pool already has an LLM judgement (qrels/llm.csv).')
        return

    if args.dry_run:
        characters = sum(len(SYSTEM) + len(prompt(need, documents[doc_id])) for need, doc_id in pairs)
        print(f'{len(pairs)} judgements to make with {args.model}, about {characters // 4:,} input tokens '
              f'(4 characters per token, a rough estimate).')
        need, doc_id = pairs[0]
        print(f'\nFirst request ({need["id"]}, {doc_id}), first 1500 characters:\n')
        print(SYSTEM + '\n\n' + prompt(need, documents[doc_id])[:1500] + ' [...]')
        return

    import anthropic
    client = anthropic.Anthropic()
    new_file = not os.path.exists(LLM_QRELS)
    lock = threading.Lock()
    done, failed = 0, []
    with open(LLM_QRELS, 'a', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(judge, client, args.model, need, documents[doc_id]): (need['id'], doc_id)
                       for need, doc_id in pairs}
            try:
                for future in as_completed(futures):
                    need_id, doc_id = futures[future]
                    try:
                        result = future.result()
                    except anthropic.AuthenticationError:
                        pool.shutdown(cancel_futures=True)
                        sys.exit('No valid credentials: run `ant auth login` or set ANTHROPIC_API_KEY, then try again.')
                    except anthropic.NotFoundError as error:
                        pool.shutdown(cancel_futures=True)
                        sys.exit(f'Model {args.model} not found: {error.message}')
                    except anthropic.RateLimitError:
                        failed.append((need_id, doc_id, 'rate limited after retries'))
                        continue
                    except anthropic.APIStatusError as error:
                        failed.append((need_id, doc_id, f'HTTP {error.status_code}: {error.message}'))
                        continue
                    except anthropic.APIConnectionError as error:
                        failed.append((need_id, doc_id, f'connection error: {error}'))
                        continue
                    except RuntimeError as error:
                        failed.append((need_id, doc_id, str(error)))
                        continue
                    with lock:  # one row at a time, written at once: an interrupted run keeps its work
                        writer.writerow({'need': need_id, 'id': doc_id, **result})
                        file.flush()
                        done += 1
                    print(f'[{done}/{len(pairs)}] {need_id} {doc_id}: '
                          f'{"relevant" if result["relevant"] == "1" else "not relevant"}')
            except KeyboardInterrupt:
                pool.shutdown(cancel_futures=True)
                print('\nStopped; the judgements made so far are saved. Run again to continue.')
    print(f'\n{done} judgements saved in qrels/llm.csv.')
    for need_id, doc_id, reason in failed:
        print(f'  not judged: {need_id} {doc_id} ({reason}); run again to retry')
    report(agreement(read_human(), read_llm()))


def agreement(human: dict, llm: dict) -> dict:
    """Cohen's kappa between the human and the LLM judgements, on the pairs judged by both."""
    pairs = [(need, doc_id, label, llm[need][doc_id]) for need, docs in human.items()
             for doc_id, label in docs.items() if label in ('0', '1') and doc_id in llm.get(need, {})]

    def kappa(items):
        n = len(items)
        if not n:
            return {'pairs': 0}
        both_relevant = sum(h == '1' and m == '1' for *_, h, m in items)
        both_not = sum(h == '0' and m == '0' for *_, h, m in items)
        human_only = sum(h == '1' and m == '0' for *_, h, m in items)
        llm_only = sum(h == '0' and m == '1' for *_, h, m in items)
        observed = (both_relevant + both_not) / n
        p_human, p_llm = (both_relevant + human_only) / n, (both_relevant + llm_only) / n
        expected = p_human * p_llm + (1 - p_human) * (1 - p_llm)
        return {'pairs': n, 'agreement': observed,
                'kappa': (observed - expected) / (1 - expected) if expected < 1 else 1.0,
                'both relevant': both_relevant, 'both not relevant': both_not,
                'relevant only for humans': human_only, 'relevant only for the LLM': llm_only}

    per_need = {need: kappa([p for p in pairs if p[0] == need]) for need in human}
    return {'overall': kappa(pairs), 'per need': per_need,
            'disagreements': [(need, doc_id, h, m) for need, doc_id, h, m in pairs if h != m]}


def report(result: dict):
    overall = result['overall']
    if not overall['pairs']:
        print('No document has both a human and an LLM judgement yet.')
        return
    print(f'\nAgreement with the human judgements on {overall["pairs"]} documents: '
          f'{overall["agreement"]:.1%}, Cohen\'s kappa = {overall["kappa"]:.2f}')
    print(f'  both relevant {overall["both relevant"]}, both not relevant {overall["both not relevant"]}, '
          f'relevant only for humans {overall["relevant only for humans"]}, '
          f'relevant only for the LLM {overall["relevant only for the LLM"]}')
    for need, values in result['per need'].items():
        if values['pairs']:
            print(f'  {need:4} {values["pairs"]:3} documents  agreement {values["agreement"]:.0%}  '
                  f'kappa {values["kappa"]:.2f}')


def write_agreement(result: dict):
    """results/llm_agreement.json and results/llm_disagreements.csv (with the reason of the LLM)."""
    os.makedirs(os.path.join(HERE, 'results'), exist_ok=True)
    with open(os.path.join(HERE, 'results', 'llm_agreement.json'), 'w', encoding='utf-8') as file:
        json.dump({k: v for k, v in result.items() if k != 'disagreements'}, file, indent=2)
    titles = {}
    for name in os.listdir(QRELS):
        if name.startswith('N') and name.endswith('.csv'):
            with open(os.path.join(QRELS, name), encoding='utf-8') as file:
                titles.update({row['id']: row['title'] for row in csv.DictReader(file)})
    reasons = read_reasons()
    with open(os.path.join(HERE, 'results', 'llm_disagreements.csv'), 'w', newline='', encoding='utf-8') as file:
        writer = csv.writer(file)
        writer.writerow(['need', 'id', 'title', 'human', 'llm', 'llm reason'])
        for need, doc_id, h, m in result['disagreements']:
            writer.writerow([need, doc_id, titles.get(doc_id, ''), h, m, reasons.get((need, doc_id), '')])


def excerpt(need: dict, doc: dict, passages: list, words: int = 80, best: int = 3) -> str:
    """A short view of a document for a judge with a limited budget: the start of the summary and the
    `best` passages of the document closest to the need (chosen by the cross-encoder of rerank.py,
    which runs locally). Used instead of the whole text when the judge is the Claude Code session."""
    import rerank
    summary = ' '.join((doc.get('summary') or '').split()[:words])
    chosen = []
    if passages:
        scores = rerank.score_pairs(need['q_nl'], [f'{doc["title"]}. {p["text"]}' for p in passages])
        chosen = [p for _, p in sorted(zip(scores, passages), key=lambda x: -x[0])[:best]]
    parts = [f'### {need["id"]} | {doc["id"]} | {doc["title"]}', f'SUMMARY: {summary}...']
    parts += [f'[{p["section"]}] {" ".join(p["text"].split())}' for p in chosen]
    return '\n'.join(parts)


def prepare(pairs: list, path: str):
    """Writes the excerpts of the given (need id, document id) pairs to `path`, without any judgement."""
    import rerank
    config = load_config()
    needs = {need['id']: need for need in config['needs']}
    with open(DOCUMENTS, encoding='utf-8') as file:
        documents = {doc['id']: doc for doc in json.load(file)}
    passages = {}
    for p in rerank.passages_of(sorted({doc_id for _, doc_id in pairs})):
        passages.setdefault(p['parent_id'], []).append(p)
    with open(path, 'w', encoding='utf-8') as file:
        for need_id, doc_id in pairs:
            file.write(excerpt(needs[need_id], documents[doc_id], passages.get(doc_id, [])) + '\n\n')


def sample(per_need: int, seed: int = 0):
    """Documents judged only by the LLM, chosen at random in each need, for the group to judge by hand."""
    human, llm = read_human(), read_llm()
    rng = random.Random(seed)
    rows = []
    for need, docs in human.items():
        candidates = sorted(d for d, label in docs.items() if label not in ('0', '1') and d in llm.get(need, {}))
        rows += [(need, d) for d in rng.sample(candidates, min(per_need, len(candidates)))]
    path = os.path.join(HERE, 'results', 'human_sample.csv')
    with open(path, 'w', newline='', encoding='utf-8') as file:
        writer = csv.writer(file)
        writer.writerow(['need', 'id'])
        writer.writerows(rows)
    print(f'{len(rows)} documents in results/human_sample.csv. Judge them in qrels/<need>.csv, without looking '
          f'at qrels/llm.csv, and run `llm_judge.py agreement` again.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', nargs='?', default='judge', choices=['judge', 'agreement', 'sample'])
    parser.add_argument('per_need', nargs='?', type=int, default=4, help='for sample: documents per need')
    parser.add_argument('--model', default=MODEL)
    parser.add_argument('--limit', type=int, default=0, help='judge at most this many pairs')
    parser.add_argument('--workers', type=int, default=8, help='requests in parallel')
    parser.add_argument('--dry-run', action='store_true', help='show what would be sent, without calling the API')
    args = parser.parse_args()
    if args.command == 'judge':
        run_judge(args)
    elif args.command == 'agreement':
        result = agreement(read_human(), read_llm())
        report(result)
        write_agreement(result)
        print('-> results/llm_agreement.json, results/llm_disagreements.csv')
    else:
        sample(args.per_need)
