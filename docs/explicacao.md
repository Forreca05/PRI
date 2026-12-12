# O que mudou na entrega final: explicação para o grupo

Resumo numa frase: cada exploração individual corresponde a **um pipeline dos slides "Information Retrieval Pipelines"**, todas foram avaliadas no **pool completo** (o top 10 de todos os 27 setups, todo julgado), e o **sistema final é o boosted com o tesauro de sinónimos**.

---

## 1. A regra: uma exploração = um pipeline dos slides

| Slide | Pipeline | Quem | Sistemas (nomes em `solr/queries.json`) | Código |
|---|---|---|---|---|
| 1 | BM25 (base do grupo) | grupo | `boosted`, `simple`, `schemaless` + ablações `boosted_no_filter`, `boosted_no_weights`, `boosted_no_proximity` | `search.py` |
| 2 | Query reformulation (tesauro) | Emilie | `synonyms` (**sistema final**), `synonyms_full`, `synonyms_raw` | `synonyms.py`, `synonyms.txt` |
| 3 | Pseudo-relevance feedback | José | `prf`, `prf_docs5`, `prf_terms20`, `prf_raw` | `prf.py` |
| 7+8 | Dense retrieval (bi-encoder, passagens) | João Ferreira | `semantic`, `semantic_summary`, `semantic_mean`, `semantic_sum`, `semantic_keywords` | `semantic.py` |
| 11 | Hybrid (RRF lexical + denso) | João Ferreira | `hybrid`, `hybrid_summary` | `semantic.py` |
| 13 | Cross-encoder re-ranking | João Marques | `rerank_fused`, `rerank`, `rerank_fused05`, `rerank_d20`, `rerank_hybrid`, `rerank_synonyms`, `rerank_l12` | `rerank.py` |
| 18 | LLM relevance judgements | grupo | (não é um sistema, é avaliação) | `llm_judge.py` |

O bloco `"families"` de `solr/queries.json` é a fonte única desta tabela: o `evaluate.py`, o website e os nomes das figuras (`results/pr_s02_query_reformulation.png`, etc.) leem tudo daí. O relatório **não** diz quem fez cada exploração nem fala em slides; diz só que cada membro explorou uma. A explicação de cada slide, caixa a caixa, está em `docs/exploracoes.md`.

## 2. Cada pipeline em poucas linhas

- **Slide 1, BM25.** eDisMax com pesos por campo (`qf`), proximidade (`pf2`) e filtro pelo tipo de documento. Nas ablações, tirar o filtro de tipo é o que mais custa (MAP 0,247 → 0,136, p = 0,002); tirar os pesos ou a proximidade muda menos de 0,03.
- **Slide 2, tesauro.** A query é expandida com 38 grupos de sinónimos de F1. Os sinónimos têm peso 0,5, e há duas regras: um sinónimo que o stemmer reduz a um termo que já está na query é ignorado, e os *n* sinónimos de uma expressão partilham o peso (0,5/√*n* cada). `synonyms_full` usa peso 1; `synonyms_raw` não tem as duas regras.
- **Slide 3, PRF.** Corre o boosted, assume que os 10 primeiros são relevantes e acrescenta os 10 melhores termos (peso total 0,5, à RM3). Filtros: tira nomes de pilotos/equipas/sítios/meses, conta o df só no tipo da need, ignora termos em mais de 35% dos documentos; os termos novos ficam fora do `pf2`. `prf_raw` é a versão sem filtros.
- **Slides 7+8, dense retrieval.** Passagens de ≤180 palavras com o título à frente, vetores `all-MiniLM-L6-v2` no core `f1_passages` (HNSW). Cada documento vale a sua melhor passagem; as variantes usam a média, a soma das 3 melhores, só o resumo, ou a query em palavras-chave.
- **Slide 11, hybrid.** Junta o boosted e o denso com Reciprocal Rank Fusion (k = 60).
- **Slide 13, cross-encoder.** Reordena o top 50 do boosted com `ms-marco-MiniLM-L6-v2`; a nota final é 0,7·CE + 0,3·BM25 (normalizadas). Variantes: só CE, 0,5/0,5, top 20, partir do híbrido ou do tesauro, modelo de 12 camadas.

## 3. Resultados (pool completo)

**Pool.** O top 10 de todos os 27 setups está julgado: 763 documentos, 285 relevantes. Por isso o `evaluate.py` normal já é justo para todos. Os MAP são mais baixos do que na entrega 2 (boosted 0,25 em vez de 0,54), porque a AP divide pelos relevantes do pool, que cresceu muito; o P@10 é o mesmo (0,66).

| Sistema | MAP | P@10 | nDCG@10 | melhor/pior que boosted | p |
|---|---|---|---|---|---|
| **synonyms (slide 2), sistema final** | **0,262** | 0,68 | 0,70 | 8/1 | **0,049** |
| rerank_fused05 (slide 13) | 0,262 | 0,66 | 0,70 | 7/6 | 0,34 |
| rerank_l12 | 0,259 | 0,70 | 0,71 | 8/5 | 0,71 |
| rerank_fused | 0,255 | 0,67 | 0,69 | 7/6 | 0,79 |
| prf (slide 3) | 0,252 | 0,66 | 0,67 | 5/0 | 0,061 |
| boosted (slide 1) | 0,247 | 0,66 | 0,66 | — | — |
| hybrid (slide 11) | 0,193 | 0,60 | 0,60 | 6/7 | 0,18 |
| semantic_keywords (slides 7+8) | 0,166 | 0,52 | 0,53 | 5/8 | 0,10 |
| semantic | 0,133 | 0,45 | 0,44 | 5/8 | 0,048 (pior) |

**O que se conclui:**
- **Tesauro:** o único significativamente melhor, mas o ganho é pequeno (+0,015). Maior ganho na N8 (nDCG 0,59 → 0,86). Sem as duas regras, os 6 sinónimos de *rain* pesavam 3× a palavra e a N2 caía de 0,20 para 0,04.
- **Reranking:** ganha muito nas needs de pilotos (N7 0,15 → 0,39; N8 nDCG 0,59 → 1,00, troca Tingelstad/Scarborough por vencedores) e na N2, mas perde nas outras corridas (N1 0,31 → 0,17: põe em 1.º a França 2000, que fala de pneus e paragens mas foi ganha com uma ultrapassagem em pista). Não é significativo e demora dezenas de segundos por query em CPU (29 a 44 s medidos).
- **PRF:** sem filtros desvia o tema (nomes de pilotos na N4: 0,42 → 0,10); com filtros é seguro mas quase não muda nada.
- **Semântico sozinho:** fraco nas corridas, bom nas needs com tema distintivo (N8, N9, N11).
- **Hipótese:** só em parte confirmada. O significado conta quando um modelo lê a query e o texto juntos, e só para relações como "ganhou" vs "participou"; as relações causais (N1, N3) continuam difíceis.
- **Cuidado:** com 26 comparações, um p < 0,05 pode aparecer por acaso. O relatório diz isto e escolhe o tesauro por ser consistente (só piora numa need).

## 4. Slide 18: julgamentos com LLM

- **Calibração:** o Claude julgou às cegas 52 documentos que nós já tínhamos julgado (4 por need): acordo de 75%, κ = 0,51. Oito dos 13 desacordos vinham de uma regra que seguíamos sem a ter escrito (documento de outro tipo nunca é relevante), que foi acrescentada aos critérios.
- **Rótulos:** dos 504 documentos novos do pool, 21 foram julgados à mão; os outros **483** foram rotulados pelo Claude (156 relevantes), diretamente em `qrels/N*.csv`, com a justificação de cada um em **`solr/qrels/review_pending.csv`**.
- **Limitação:** o grupo reviu os rótulos duvidosos, sem alterar nenhum, mas não os 483 um a um, e o relatório diz isso. Se mudarem algum rótulo, correr `evaluate.py` e atualizar os números do relatório.

## 5. Website

Para ligar: `docker start meic_solr`, depois `.venv/bin/python solr/webapp.py`, e abrir http://localhost:8000.

- **Abre no sistema final**, o tesauro (`"final"` em `solr/queries.json`), marcado com "final" no menu RANKING. Os nomes dos setups são os da tabela de resultados do relatório (ex.: "Re-rank (0.7 CE)").
- O menu de sistemas está agrupado por pipeline; por baixo aparece uma nota com o pipeline e o que faz.
- Funcionam os 27 setups, incluindo os neurais (semantic/hybrid/rerank) com paginação e filtros.
- **Tesauro e PRF** mostram os termos acrescentados à query.
- Nos sistemas densos e de reranking aparece a **BEST PASSAGE**, a passagem que fez o documento subir.
- **COMPARE VARIANTS** põe lado a lado todas as variantes do pipeline escolhido mais o `boosted`.
- **Os botões N1–N13 pesquisam como na avaliação:** palavras-chave nos sistemas lexicais, linguagem natural nos neurais (e palavras-chave na fase BM25 do hybrid/rerank). O top 10 é o mesmo do relatório, também no modo de comparação.
- A primeira pesquisa neural demora (carrega o modelo): fazer uma antes de apresentar.

## 6. Relatório (`report/main.tex`)

Compila sem erros (20 páginas). As secções 1–5 são as da entrega 2 (só mudaram o abstract, as keywords e a introdução, que agora tem a hipótese e o plano do resto).
- **Semantic Retrieval (6)** e **Individual Explorations (7)**: tesauro, PRF e reranking, cada um com pergunta, motivação, abordagem, variantes, resultados e conclusão.
- **Extended Evaluation (8)**: needs, pool, julgamentos com LLM, métricas, ablações, tabela dos 27 setups, curvas PR, heatmap, discussão e **Final System** (boosted + tesauro).
- **Conclusão (9)**: resultados finais, resposta à hipótese e trabalho futuro.
- **Apêndices**: critérios e queries, queries em linguagem natural, sequências R/N do top 10 de cada pipeline, curvas PR de cada pipeline.

## 7. Comandos úteis

```bash
docker start meic_solr
.venv/bin/python solr/search.py                 # corre todos os sistemas (~15 min, por causa do reranking)
.venv/bin/python solr/search.py prf synonyms    # só alguns sistemas
.venv/bin/python solr/evaluate.py               # métricas, figuras e significância -> solr/results/
.venv/bin/python solr/llm_judge.py agreement    # κ entre nós e o LLM
.venv/bin/python solr/webapp.py                 # website em localhost:8000
```

As figuras do relatório são cópias de `solr/results/`: `precision_recall.png` → `report/imgs/extended_pr.png`, `ap_heatmap.png` → `report/imgs/extended_heatmap.png`, e `pr_s*.png` → `report/imgs/`.

Nota: o índice vetorial (HNSW) é aproximado. Depois de uma reindexação, 1 ou 2 documentos lá em baixo no ranking do semântico/híbrido podem mudar, e isso não é um bug.

## 8. Ainda em aberto

1. Ler o relatório e preparar a apresentação.
