# O que mudou na entrega final: explicação para o grupo

Resumo numa frase: cada exploração individual corresponde agora a **um pipeline dos slides "Information Retrieval Pipelines"**. Isso está explícito no código, no website e no relatório. Também se acrescentou o slide 18 (julgamentos com LLM), que serve para avaliar de forma justa os sistemas novos.

---

## 1. A regra: uma exploração = um pipeline dos slides

O enunciado pede que a exploração de cada membro seja um dos pipelines do PowerPoint. Ficou assim:

| Slide | Pipeline | Quem | Sistemas (nomes em `solr/queries.json`) | Código |
|---|---|---|---|---|
| 1 | BM25 (base do grupo) | grupo | `boosted`, `simple`, `schemaless` + ablações `boosted_no_filter`, `boosted_no_weights`, `boosted_no_proximity` | `search.py` |
| 2 | Query reformulation (sinónimos) | Emilie | `synonyms`, `synonyms_full` | `synonyms.py`, `synonyms.txt` |
| 3 | Pseudo-relevance feedback | José | `prf`, `prf_docs5`, `prf_terms20` | `prf.py` |
| 7+8 | Dense retrieval (bi-encoder, passagens) | João Ferreira | `semantic`, `semantic_summary`, `semantic_mean`, `semantic_sum`, `semantic_keywords` | `semantic.py` |
| 11 | Hybrid (RRF lexical + denso) | João Ferreira | `hybrid`, `hybrid_summary` | `semantic.py` |
| 13 | Cross-encoder re-ranking | João Marques | `rerank`, `rerank_d20`, `rerank_hybrid` | `rerank.py` |
| 18 | LLM relevance judgements | grupo | (não é um sistema, é avaliação) | `llm_judge.py` |

O bloco `"families"` em `solr/queries.json` é a fonte única desta tabela. Cada família guarda o slide, o autor, a descrição e os sistemas. O `evaluate.py`, o website e os nomes das figuras (`results/pr_s02_query_reformulation.png`, etc.) leem tudo daí. **O número do slide aparece sempre no nome**, para não haver dúvidas sobre que exploração é qual. A explicação de cada slide, caixa a caixa do diagrama, está em `docs/exploracoes.md`, com frases prontas para a apresentação.

## 2. Cada pipeline em poucas linhas

- **Slide 1, BM25.** eDisMax no Solr com pesos por campo (`qf`), proximidade (`pf2/ps2`) e filtro pelo tipo de documento (race/driver/team/circuit). As ablações tiram uma peça de cada vez. Tirar o filtro de tipo é o que mais custa (MAP 0,544 → 0,296). Tirar a proximidade quase não muda nada.
- **Slide 2, reformulação.** Antes de pesquisar, a query é expandida com um tesauro de F1 (37 grupos, por exemplo "safety car" ↔ "SC" / "pace car"). Os termos acrescentados entram com peso mais baixo. `synonyms_full` usa todos os grupos, `synonyms` só os mais seguros.
- **Slide 3, PRF.** Corre o BM25, assume que os primeiros k documentos são relevantes, escolhe os termos mais característicos (tf·idf, à Rocchio/RM3 simplificado) e volta a pesquisar com eles. As variantes mudam o número de documentos (5) e de termos (20).
- **Slides 7+8, dense retrieval.** Os documentos são partidos em passagens de ≤180 palavras, cada uma com o título à frente. As passagens viram vetores (modelo `all-MiniLM-L6-v2`), guardados no core `f1_passages` com índice HNSW. A query em linguagem natural vira um vetor e procura os vizinhos mais próximos. As variantes mudam a forma de juntar passagens num documento (máximo, média, soma das 3 melhores), indexam só o resumo, ou usam a query em palavras-chave.
- **Slide 11, hybrid.** Junta o ranking BM25 (`boosted`) e o denso com Reciprocal Rank Fusion (k=60): cada documento soma 1/(60+posição) de cada lista.
- **Slide 13, cross-encoder.** Pega nos primeiros 50 documentos do BM25 e volta a ordená-los com um cross-encoder (`ms-marco-MiniLM-L6-v2`), que lê a query e a passagem juntas. `rerank_d20` só reordena o top 20. `rerank_hybrid` parte do híbrido em vez do BM25.

## 3. Resultados (listas condensadas)

**O problema.** Os nossos julgamentos foram feitos sobre os documentos que os sistemas lexicais devolviam, e um documento que ninguém julgou conta como não relevante. Por isso os sistemas novos pareciam péssimos: do top 10 do semântico só 27 de 130 documentos tinham sido julgados.

**A solução.** Usam-se listas condensadas (Sakai, 2007):
- `condensed.py` corre cada sistema até ao top 50, sem mexer nos `qrels`;
- `evaluate.py --qrels human --condensed` tira dos rankings os documentos que ninguém julgou e avalia os primeiros 10 que sobram;
- todos os sistemas ficam comparados só em documentos julgados por nós, sem IA;
- os resultados (tabela, gráficos e significância) ficam em `solr/results/condensed/`.

| Sistema | MAP | P@10 | nDCG@10 | melhor/pior que boosted | p |
|---|---|---|---|---|---|
| **rerank (slide 13), sistema final** | **0,65** | **0,72** | **0,83** | 10/3 | **0,048** |
| rerank_d20 | 0,63 | 0,69 | 0,82 | 9/4 | 0,12 |
| hybrid_summary (slide 11) | 0,59 | 0,68 | 0,78 | 9/3 | **0,039** |
| synonyms (slide 2) | 0,57 | 0,68 | 0,77 | 9/3 | 0,49 |
| boosted (slide 1) | 0,54 | 0,66 | 0,75 | — | — |
| prf (slide 3) | 0,53 | 0,64 | 0,74 | 4/7 | 0,47 |
| semantic_keywords (slides 7+8) | 0,45 | 0,53 | 0,63 | 6/7 | 0,25 |
| semantic (slides 7+8) | 0,36 | 0,40 | 0,54 | 4/9 | 0,03 |

**O que se conclui:**
- **Reranking:** ganha muito nas needs de pilotos. Na N8 o boosted punha à frente pilotos que só correram em Indianapolis (Tingelstad, Scarborough); o cross-encoder troca-os por vencedores (Gurney, Foyt, Clark…), e a AP sobe de 0,33 para 0,80. Perde na N1: põe em 1.º o GP do Mónaco de 2025, que fala muito da regra das duas paragens, mas não foi isso que decidiu o vencedor.
- **Semântico sozinho:** é fraco nas corridas, porque todos os relatórios de corrida falam de chuva, acidentes e boxes. É bom nas equipas (N9, N11). No híbrido ajuda.
- **Sinónimos:** quase não muda nada (+0,03, não significativo). Ganha na N8 e perde na N2, onde "shower" e "damp" aparecem em todos os relatórios.
- **PRF:** desvia o tema. Acrescenta nomes de pilotos e equipas em vez de palavras da need; na N7 acrescenta "le", "hours" e "mans".
- **Hipótese:** só em parte confirmada. O significado conta, mas compensa quando um modelo lê a query e o texto juntos, não quando os compara como vetores separados.

## 4. Slide 18: julgamentos com LLM

**Ideia.** O pool (a união do top dos 21 sistemas) tem **751 documentos**. Só **259** foram julgados por nós e faltam **492**. Julgar 492 à mão é muito. O slide 18 propõe usar um LLM como juiz, desde que se meça primeiro se ele concorda com os humanos.

**Regras que pusemos:**
- Os julgamentos humanos ficam em `qrels/N*.csv` e **nunca são alterados**. Os do LLM vão para `qrels/llm.csv` e só contam onde nenhum de nós julgou.
- O `evaluate.py --qrels human|llm|combined` deixa ver os resultados de cada forma.
- O acordo mede-se com o κ de Cohen (`llm_judge.py agreement`).
- Cada need tem agora em `queries.json` os critérios "relevant" / "not_relevant", copiados do apêndice do relatório. O juiz recebe esses critérios.

**Como foi feito.** Não há API gratuita e a chave da Anthropic é paga, por isso o juiz é o próprio Claude, dentro da sessão do Claude Code. Para gastar menos, não lê o documento inteiro. Lê um **excerto**: as primeiras 80 palavras do resumo e as 3 passagens mais próximas da need, escolhidas localmente pelo cross-encoder (funções `excerpt()` / `prepare()` em `llm_judge.py`). O código para usar a API (`llm_judge.py judge`) também existe, se um dia houver créditos.

**Calibração (já feita).** O Claude julgou **às cegas 52 documentos que nós já tínhamos julgado** (4 por need):

- Acordo de **75%**, κ = **0,51** (moderado).
- Perfeito em N1, N2, N3, N6, N7, N8 e N13. Mau em N4, N9, N10 e N11.
- Quase todos os erros foram do mesmo tipo: o LLM disse relevante e nós dissemos que não (12 de 13).
- **8 desses erros vêm de uma regra implícita nossa:** o documento tem de ser do tipo da need. Nunca marcámos como relevante um documento do tipo errado (0 em 72); por exemplo, na N4 (colisão entre colegas de equipa) a página do piloto Chilton não conta. Com esta regra o acordo passa para ~90% (κ ≈ 0,79). Este valor é otimista, porque a regra foi descoberta depois de ver as nossas etiquetas. **No relatório deve aparecer o 0,51 às cegas** e a regra como lição aprendida.
- Os 5 desacordos que sobram são de critério. **Precisamos de decidir em grupo:**
  - **N9:** Talbot-Lago e Frazer Nash, fabricantes de carros que colapsaram financeiramente. Contam como "equipas"? Nós dissemos que não.
  - **N11:** Toro Rosso → AlphaTauri. Nós dissemos relevante, apesar de ser um rebrand para promover uma marca do mesmo dono. De Tomaso, comprado pela Ford, ficou como não relevante.
  - **N12:** chicane posta no Circuit Gilles Villeneuve por causa dos acidentes de Imola, ou seja, num **outro** circuito. Nós dissemos que não.

**Decisão.** Com κ = 0,51 não usámos etiquetas do LLM nos resultados: as listas condensadas (secção 3) resolvem o problema só com julgamentos humanos. Ficaria por julgar 473 documentos (os outros 19 de tipo errado ficam automaticamente não relevantes). Pela calibração isso custa ~500 mil tokens, por isso ainda não avançou; a ideia é fazê-lo por lotes de ~60. Também se pode correr `llm_judge.py sample 4`, que gera 4 documentos por need julgados só pelo LLM, para os verificarmos à mão.

## 5. Website

Para ligar: `docker start meic_solr`, depois `.venv/bin/python solr/webapp.py`, e abrir http://localhost:8000.

- O menu de sistemas está agrupado por **"Slide N · pipeline"**. Por baixo aparece uma nota com o slide, o autor e o que o pipeline faz.
- Funcionam todos os 21 sistemas, incluindo os neurais (semantic/hybrid/rerank) com paginação, filtros e destaque das palavras.
- **Sinónimos e PRF** mostram em "chips" os termos que foram acrescentados à query.
- Nos sistemas densos e de reranking aparece a **BEST PASSAGE**, a passagem que fez o documento subir.
- **COMPARE VARIANTS** põe lado a lado todas as variantes do pipeline escolhido mais o `boosted`, com o ecrã inteiro.
- Os exemplos de needs usam a frase em linguagem natural nos sistemas neurais.
- Se o core `f1_passages` não existir, a app explica o que falta em vez de rebentar.

## 6. Relatório (`report/draft/main.tex`)

`report/main.tex` é o que foi entregue e não se mexe. O draft compila sem erros (21 páginas) e já não tem TODOs, tirando o do anexo de GenAI. O que lá está:
- **Introdução:** a hipótese central (as needs difíceis dependem do significado, não das palavras exatas).
- **Explorações:** cada uma (sinónimos, PRF, reranking) tem resultados, exemplos concretos e conclusão.
- **Extended Evaluation:**
  - listas condensadas;
  - calibração do juiz LLM (κ = 0,51; regra do tipo);
  - ablações;
  - tabela com os 21 setups;
  - curvas PR, heatmap e discussão.
- **Final System:** boosted + cross-encoder no top 50, com o top 20 como alternativa mais rápida.
- **Abstract e conclusão:** com os resultados finais e a resposta à hipótese.
- **Apêndice:** curvas PR de cada pipeline.

Cada um deve ler e ajustar a sua secção, porque o texto foi escrito por mim com base nos resultados.

## 7. Comandos úteis

```bash
docker start meic_solr
.venv/bin/python solr/search.py                 # corre todos os sistemas (~15 min, por causa do reranking)
.venv/bin/python solr/search.py prf synonyms    # só alguns sistemas
.venv/bin/python solr/evaluate.py               # métricas, figuras e significância
.venv/bin/python solr/evaluate.py --qrels human # só com julgamentos humanos
.venv/bin/python solr/condensed.py              # rankings até ao top 50 (~15 min)
.venv/bin/python solr/evaluate.py --qrels human --condensed   # os números do relatório -> results/condensed/
.venv/bin/python solr/llm_judge.py agreement    # κ entre nós e o LLM
.venv/bin/python solr/llm_judge.py sample 4     # amostra para verificar o LLM à mão
.venv/bin/python solr/webapp.py                 # website em localhost:8000
```

Nota: o índice vetorial (HNSW) é aproximado. Depois de uma reindexação, 1 ou 2 documentos lá em baixo no ranking do semântico/híbrido podem mudar, e isso não é um bug.

## 8. Ainda em aberto

1. Os 3 desacordos de critério do juiz LLM (N9, N11, N12) só servem para discussão; não afetam os resultados.
2. Rever o texto do relatório e a apresentação.
