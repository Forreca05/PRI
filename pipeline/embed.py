"""Step 6 - Splits every document into passages and computes a dense vector for each one.

The embedding model reads at most 256 word pieces (about 200 words), but the median document
has 840 words and the longest more than 14 000, so a single vector per document would only
represent its first paragraphs. Each text section is therefore split at paragraph boundaries
into passages of at most MAX_WORDS words, and each passage gets its own vector. A document is
later scored by its best passage (see solr/semantic.py).

Every passage starts with the title of its document, so that a passage such as "He returned
in 1977..." keeps the name of the entity it talks about.

Output: data/processed/passages.json - one Solr document per passage:
    {id, parent_id, type, section, position, title, text, vector}
"""
import re

from sentence_transformers import SentenceTransformer

from utils import DOCUMENTS_PATH, PASSAGES_PATH, read_json, write_json

MODEL = 'sentence-transformers/all-MiniLM-L6-v2'
MAX_WORDS = 180
TEXT_FIELDS = ['summary', 'background', 'qualifying', 'race', 'post_race', 'other',
               'biography', 'history', 'layout', 'events']
SENTENCE_END = re.compile(r'(?<=[.!?])\s+')


def split_long(paragraph: str) -> list:
    """A paragraph longer than MAX_WORDS is cut at sentence boundaries."""
    pieces, current = [], []
    for sentence in SENTENCE_END.split(paragraph):
        words = sentence.split()
        if current and len(current) + len(words) > MAX_WORDS:
            pieces.append(' '.join(current))
            current = []
        current += words
        while len(current) > MAX_WORDS:  # a single sentence longer than the limit
            pieces.append(' '.join(current[:MAX_WORDS]))
            current = current[MAX_WORDS:]
    if current:
        pieces.append(' '.join(current))
    return pieces


def passages(text: str) -> list:
    """Groups consecutive paragraphs into passages of at most MAX_WORDS words."""
    result, current = [], []
    for paragraph in (p.strip() for p in text.split('\n\n')):
        for piece in split_long(paragraph) if paragraph else []:
            words = piece.split()
            if current and len(current) + len(words) > MAX_WORDS:
                result.append(' '.join(current))
                current = []
            current += words
    if current:
        result.append(' '.join(current))
    return result


if __name__ == '__main__':
    documents = read_json(DOCUMENTS_PATH)
    rows = []
    for doc in documents:
        position = 0
        for field in TEXT_FIELDS:
            for text in passages(doc.get(field) or ''):
                rows.append({'id': f'{doc["id"]}#{position}', 'parent_id': doc['id'], 'type': doc['type'],
                             'section': field, 'position': position, 'title': doc['title'], 'text': text})
                position += 1
    print(f'{len(rows)} passages from {len(documents)} documents '
          f'({len(rows) / len(documents):.1f} per document)')

    model = SentenceTransformer(MODEL)
    vectors = model.encode([f'{r["title"]}. {r["text"]}' for r in rows], batch_size=64,
                           normalize_embeddings=True, show_progress_bar=True)
    for row, vector in zip(rows, vectors):
        row['vector'] = [round(float(x), 6) for x in vector]
    write_json(PASSAGES_PATH, rows)
    print(f'-> {PASSAGES_PATH}')
