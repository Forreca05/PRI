# As explorações e os slides "Information Retrieval Pipelines"

Cada membro explorou **um** dos pipelines dos slides da cadeira (pri2627-00b-ir-pipelines.pdf).
Este guia diz qual é o slide de cada exploração e, caixa a caixa do diagrama do slide, onde
está essa caixa no nosso código. Serve para perceberes o que foi feito e para o explicares na
apresentação.

O número do slide aparece em quatro sítios, sempre o mesmo:

- no `solr/queries.json`, na chave de cada família: `"s02_query_reformulation"` = slide 2;
- nas figuras da avaliação: `solr/results/pr_s02_query_reformulation.png`;
- na webapp: etiqueta **SLIDE 2** por baixo do menu RANKING;
- no relatório: título da subsecção e tabela das explorações.

## Resumo

| Slide | Pipeline | Quem | Sistemas | O que muda em relação ao Boosted |
|---|---|---|---|---|
| 1 | BM25 baseline | (referência) | `boosted`, `simple`, `schemaless` | — é a referência |
| 2 | Query reformulation | Emilie | `synonyms` (sistema final), `synonyms_full`, `synonyms_raw` | a query é reescrita com sinónimos **antes** do BM25 |
| 3 | Pseudo-relevance feedback | José | `prf`, `prf_docs5`, `prf_terms20`, `prf_raw` | duas pesquisas BM25; a segunda usa termos RM3 dos 10 primeiros resultados (com filtragem de entidades/tipo e isolamento do `pf2`) |
| 7 + 8 | Dense retrieval + multi-vector documents | João Ferreira | `semantic*` | **não usa BM25**: compara vetores (significado) em vez de palavras |
| 11 | Hybrid retrieval | João Ferreira | `hybrid`, `hybrid_summary` | junta a lista do BM25 e a lista densa (RRF) |
| 13 | Cross-encoder re-ranking | João Marques | `rerank_fused`, `rerank`, `rerank_fused05`, `rerank_d20`, `rerank_hybrid`, `rerank_synonyms`, `rerank_l12` | reordena o top 50 com um modelo que lê query e passagem juntas, e junta o score dele com o do BM25 |
| 18 | LLM relevance judgements | grupo | — (avaliação) | julga com um LLM os documentos que ninguém julgou e mede o acordo connosco |

Os slides 2 e 3 são **expansão de query** (mexem na query, o motor continua a ser o BM25).
Os slides 7, 8, 11 e 13 são **neurais** (usam modelos treinados). O slide 18 não é um sistema
de pesquisa: é uma forma de **avaliar**.

---

## Slide 1 — BM25 baseline (a referência)

```
Documents → Text processing → Inverted index        Query → Text processing → BM25 (weighted fields) → Ranked list
```

| Caixa do slide | No nosso projeto |
|---|---|
| Text processing (tokenize · normalize) | tipo `f1_text` em `solr/schema.json`: minúsculas, sem acentos, sem stopwords, stemming de Porter |
| Inverted index (fields) | core `f1` do Solr, um campo por secção (`summary`, `race`, `biography`, …) |
| BM25 (weighted fields) | sistema `boosted`: `qf` com pesos (`summary^3`, `race^2`, …), `pf2` (bónus a palavras próximas) e filtro por tipo |

**Ablação** (`boosted_no_filter`, `boosted_no_weights`, `boosted_no_proximity`): tira-se uma peça
de cada vez ao Boosted, para saber qual delas explica o resultado. Não é a exploração de ninguém.

## Slide 2 — Query reformulation (Emilie)

```
Query → Rewrite (expand · correct · rephrase) → Text processing → BM25 → Ranked list
            ↑
        Thesaurus (synonyms)
```

| Caixa do slide | No nosso projeto |
|---|---|
| Thesaurus (synonyms) | `solr/synonyms.txt`: 37 grupos de expressões equivalentes do domínio (`crash, shunt, accident…`) |
| Rewrite (expand) | `synonyms.expand()` em `solr/synonyms.py`: cada palavra ou frase da query que está num grupo traz os outros membros do grupo. Os sinónimos que o stemmer reduz a uma palavra que já está na query são ignorados (`injuries` = `injury`), e os n sinónimos de uma expressão repartem o peso 0.5 (cada um fica com 0.5/√n) |
| BM25 | os parâmetros do `boosted` |
| Rewrite (correct) | a correção ortográfica da webapp (`correct()` em `webapp.py`) também é esta caixa, mas não faz parte da avaliação |

Variantes: peso 0.5 (`synonyms`) contra peso 1 (`synonyms_full`), ou seja, os sinónimos valem
menos ou tanto quanto as palavras escolhidas por nós, e a primeira versão, sem retirar os sinónimos
repetidos pelo stemming nem repartir o peso (`synonyms_raw`): aí os 6 sinónimos de *rain* valiam
3 vezes a própria palavra e o AP do N2 caía de 0,20 para 0,04.

**Para dizer:** "Reescrevemos a query com um thesaurus de Fórmula 1 antes de a dar ao BM25, para
apanhar documentos que dizem *shunt* em vez de *crash*."

## Slide 3 — Pseudo-relevance feedback (José)

```
Query → BM25 (first pass) → Top-10 (weighted by BM25 + sections) → Filter (entities + type IDF + max_df) → RM3 expansion (isolated pf2) → BM25 (second pass) → Ranked list
```

| Caixa do slide | No nosso projeto |
|---|---|
| BM25 first pass | `run(base, docs=10)` em `expand_query()` (`solr/search.py`) |
| Top-K assumed relevant | os 10 primeiros do `boosted`, ponderados pelo score BM25 normalizado e pelos pesos de secção (`summary` ×3, secções principais ×2) |
| Domain & IDF filtering | `prf.expansion_terms()` em `solr/prf.py`: analisa tokens via `f1_text`, remove nomes estruturados (pilotos, equipas, circuitos, países, meses), calcula $\text{IDF}_\tau$ dentro do `type` pedido e descarta termos em > 35% dos documentos desse tipo |
| Expanded query (RM3, isolated `pf2`) | top-10 termos normalizados em soma RM3 ($\sum \beta_i = 0.5$); `prf.isolated_query()` separa $q_0$ (com `pf2`/`ps2`) da expansão (`pf2=''`) para não diluir queries de frases |
| BM25 second pass | `search(boosted, query isolada expandida)` |

Variantes: 5 documentos de feedback em vez de 10 (`prf_docs5`, mínimo 2 docs), 20 termos em vez de 10 (`prf_terms20`) e a ablação sem filtros nem normalização RM3 (`prf_raw`).
Os termos acrescentados a cada need estão em `solr/results/expansions/prf*.json`, e a webapp mostra-os.

**Para dizer:** "Assumimos que os 10 primeiros resultados são relevantes, filtramos nomes próprios do domínio e termos banais dentro do mesmo tipo de documento, ponderamos os candidatos ao estilo RM3 por score BM25 e por secção, e isolamos o `pf2` na segunda pesquisa para não estragar queries de frase."

## Slides 7 + 8 — Dense retrieval com multi-vector documents (João Ferreira)

```
Slide 7:  Documents → Encoder → Vector index (HNSW)      Query → Encoder (same model) → kNN (cosine) → Ranked list
Slide 8:  Documents → Split (fields + passages) → Encoder → Vector index (several per document)
          Query → Encoder → kNN (nearest vectors) → Group by document (max · sum · field weights) → Ranked list (+ best passage)
```

| Caixa do slide | No nosso projeto |
|---|---|
| Split (fields + passages) | `pipeline/embed.py`: cada secção é dividida em passagens de no máximo 180 palavras (o modelo só lê ~200), e cada passagem começa pelo título do documento |
| Encoder | `all-MiniLM-L6-v2` (bi-encoder, 384 dimensões), o mesmo para documentos e query |
| Vector index (HNSW) | core `f1_passages` do Solr, campo `DenseVectorField` com HNSW e cosseno (`solr/schema_passages.json`) |
| kNN | `{!knn f=vector topK=300}` em `semantic.knn_passages()` |
| Group by document (max · sum) | `AGGREGATIONS` em `solr/semantic.py`: `max` (melhor passagem), `sum3` (soma das 3 melhores), `mean` |
| field weights | `semantic_summary` só procura nas passagens do resumo |
| Ranked list + best passage | a webapp mostra "BEST PASSAGE · secção" em cada resultado |

Variantes: max / sum3 / mean (como juntar as passagens), resumo / todas as secções (slide 7 com
um vetor do início do documento contra o slide 8 com vários vetores) e query em linguagem natural
(`q_nl`) / query de palavras-chave (`semantic_keywords`).

**Para dizer:** "Um documento longo não cabe num vetor, por isso cada passagem tem o seu vetor e o
documento vale a sua melhor passagem. A pesquisa encontra documentos com o mesmo significado mesmo
sem as mesmas palavras."

## Slide 11 — Hybrid retrieval (João Ferreira)

```
Query → BM25 ─┐
              ├→ Fusion (RRF or weighted sum) → Ranked list
Query → Encoder → kNN ─┘
```

| Caixa do slide | No nosso projeto |
|---|---|
| BM25 | top 100 do `boosted` |
| kNN | top 100 do `semantic` (ou do `semantic_summary` em `hybrid_summary`) |
| Fusion (RRF) | `semantic.rrf()`: cada documento soma 1/(60 + posição) em cada lista. Usa só as posições, por isso não é preciso normalizar os scores do BM25 e do cosseno |

**Para dizer:** "O BM25 é bom com nomes exatos (Le Mans), a pesquisa densa é boa com paráfrases.
O RRF junta as duas listas sem ter de comparar scores de escalas diferentes."

## Slide 13 — Cross-encoder re-ranking

```
Query → BM25 → Top-100 → Cross-encoder (scores each (query, doc) pair) → Ranked list
```

| Caixa do slide | No nosso projeto |
|---|---|
| BM25 → Top-100 | top 50 do `boosted` (ou top 20 em `rerank_d20`) |
| Cross-encoder | `cross-encoder/ms-marco-MiniLM-L6-v2` em `solr/rerank.py`: lê a query `q_nl` e cada passagem **juntas** e dá um score; o documento fica com o da melhor passagem |
| Ranked list | `fuse()` em `solr/rerank.py`: 0.7 × score do cross-encoder + 0.3 × score do BM25 (ambos normalizados min-max nos 50 candidatos), para o modelo não deitar fora um documento em que o BM25 confiava por causa de uma passagem mal lida |

Variantes: sem fusão (`rerank`, só o cross-encoder), fusão a meias (`rerank_fused05`), profundidade
20 (`rerank_d20`), o top 50 do `hybrid` (`rerank_hybrid`, o exemplo do slide 2, "hybrid retrieval
followed by re-ranking") ou dos sinónimos (`rerank_synonyms`) em vez do `boosted`, e um cross-encoder
com o dobro das camadas (`rerank_l12`).

**Para dizer:** "O bi-encoder do slide 7 compara dois vetores feitos em separado. O cross-encoder lê
a query e o texto ao mesmo tempo, por isso percebe relações ('chuva' **e** 'resultado surpreendente'),
mas é lento: só dá para o aplicar a dezenas de documentos."

## Slide 18 — LLM relevance judgements (avaliação, grupo)

```
Test queries → Systems → Pool (top-10 of each run) → LLM judge → Judgments (qrels) → Evaluation (P@10 · nDCG@10)
                                       └→ Human judges (a sample) → Agreement (Cohen's κ)
```

| Caixa do slide | No nosso projeto |
|---|---|
| Test queries | as 13 needs de `solr/queries.json` |
| Systems / runs | os 27 setups, `solr/search.py` → `solr/results/<sistema>.json` |
| Pool (top-10 of each run) | `solr/qrels/N*.csv` (cada documento que algum sistema pôs no top 10) |
| LLM judge | Claude (Opus 5.5): recebe a need e os critérios `relevant`/`not_relevant`; na calibração lê um excerto, nos rótulos finais lê todas as frases do documento sobre o tema da need |
| Judgments (qrels) | os 483 documentos que ninguém tinha julgado, rotulados nos `solr/qrels/N*.csv` (nunca por cima de um julgamento nosso), com a justificação em `solr/qrels/review_pending.csv` (o grupo reviu os duvidosos, sem alterar nenhum) |
| Human judges (a sample) | 52 documentos que já tínhamos julgado (4 por need), julgados às cegas pelo LLM |
| Agreement (Cohen's κ) | `llm_judge.agreement()` → `solr/results/llm_agreement.json` e `llm_disagreements.csv` |
| Evaluation | `solr/evaluate.py` sobre o pool completo (763 documentos, 285 relevantes) |

O aviso do slide, "do not judge with the LLM used in the system", está cumprido: nenhum sistema
de pesquisa usa um LLM.

**Para dizer:** "Com 27 setups, o pool passou de 259 para 763 documentos. Antes de confiar no LLM,
medimos o acordo com os nossos julgamentos em 52 documentos: 75%, κ = 0,51. A maior parte dos desacordos
vinha de uma regra que seguíamos sem a ter escrito (documento de outro tipo nunca é relevante); depois de
a escrever, o LLM rotulou os 483 documentos que faltavam. Revimos os duvidosos, sem alterar nenhum, mas não
os 483 um a um, e o relatório diz isso como limitação."

---

## Onde ver cada exploração

- **Webapp**: `.venv/bin/python solr/webapp.py` → http://localhost:8000 → menu RANKING (agrupado por
  pipeline) → ligar **COMPARE VARIANTS** para ver todas as variantes da família lado a lado.
- **Figuras**: `solr/results/pr_s<slide>_<pipeline>.png`, uma curva precision-recall por família, sempre com o Boosted.
- **Números**: `solr/results/metrics.csv` (P@10, AP, nDCG@10) e `significance.csv` (teste contra o Boosted).
