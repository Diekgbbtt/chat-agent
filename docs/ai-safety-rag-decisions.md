# AI-safety RAG: decision tree (Phase 1)

Status: every decision below is settled with the operator.
Settled in three grilling rounds on 2026-12-07.
Branch: `ai-safety-rag`, worktree `policy-rag`.
The feature adds the `ai_safety` intent to the guard.
Questions with this intent get grounded answers from a RAG engine over three documents.
The guard stays one LLM call.
No decision here re-opens the given design decisions.

## The tree

```
AI-safety RAG feature
├── A. Retrieval core ............................ SETTLED
│   ├── A1. Embedding model: bge-small-en-v1.5 ... SETTLED
│   ├── A2. Metric: cosine ....................... SETTLED
│   ├── A3. Top-K = 8 ............................ SETTLED
│   ├── A4. Budget = accumulated score target .... SETTLED
│   ├── A5. Cascade shape and defaults ........... SETTLED
│   └── A6. HNSW M=16, ef_cons=64, ef_search=40 .. SETTLED
├── B. Infrastructure ............................ SETTLED
│   └── B1. Docker dev, apt Postgres on Nuvolos .. SETTLED
├── C. Guard contract ............................ SETTLED
│   ├── C1. Intent ai_safety, shared cap 3 ....... SETTLED
│   ├── C2. Dispatch in handler, wide refusals ... SETTLED
│   ├── C3. No _source re-mapping for ai-safety .. SETTLED
│   ├── C4. Safety first, then message order ..... SETTLED
│   ├── C5. Scope line movies vs ai-safety ....... SETTLED
│   ├── C6. Six new few-shot examples ............ SETTLED
│   └── C7. Verbatim copies, no anaphora state ... SETTLED
├── D. Answer composition ........................ SETTLED
│   ├── D1. Grounded generation, prompt only ..... SETTLED
│   └── D2. Short inline citations ............... SETTLED
├── E. Lanes ...................................... SETTLED
│   ├── E1. My lane: RAG engine, operator: doc+DB . SETTLED
│   └── E2. Handover: SQLite dump, four fields ... SETTLED
├── F. Evaluation ................................. SETTLED
│   └── F1. 15 queries, graded 0-3, NDCG@8 ....... SETTLED
└── G. Artifacts .................................. SETTLED
    └── G1. Code plus SQLite dump, no script PDF .. SETTLED
```

## A. Retrieval core

### A1. Embedding model

Decision: `BAAI/bge-small-en-v1.5`, 384 dimensions, cosine space.
The operator's lane embeds the chunks.
My lane embeds the incoming question at runtime with the same pinned model and revision.
Rationale: best retrieval quality among small models, fast on CPU and GPU, permissive license.

### A2. Vector metric

Decision: cosine similarity through the pgvector `<=>` operator.
The similarity floor, bar and budget all live on the cosine scale in [0, 1].
Rationale: thresholds stay readable and calibratable.

### A3. Top-K

Decision: K = 8.
K is a variable whose optimal value emerges from the quality assessment.
Rationale: balances context mass against latency inside the reply budget.

### A4. Similarity budget

Decision: the budget is an accumulated similarity score target S0.
Selection fills from the closest chunk and sums similarity scores until S0 is exhausted.
The floor is the minimum similarity a chunk needs to pass the first gate at all.
Rationale: the budget guarantees relevance mass, not a raw chunk count.

### A5. Cascade shape and defaults

Decision: shared bar per level, AI Act first at every level.
Both sources are tried at each bar level, closest-first fill across both.
When both sources yield nothing at the current bar, the bar deepens and the budget shrinks proportionally.
Defaults: BAR0 = 0.70, STEP = 0.10, FLOOR = 0.10, budget S0 = 1.5.
N = 24 candidates per ANN query (my provisional default, not yet operator-confirmed).
The script always runs a second, distinct retrieval with a very high bar: 0.70, cap 2 chunks (provisional).
Zero script matches is a valid outcome.
Empty retrieval across all sources returns the fixed reply.
Rationale: authority order holds at equal bar; the budget decays with the bar so weak matches do not overfill.
Amendment recorded: this cascade replaces residual filling from the given pipeline.
The encyclical is no longer a residual filler; it is a fallback source in the shared-bar loop.

### A6. HNSW defaults

Decision: M = 16, ef_construction = 64, ef_search = 40.
Fixed now, calibrated in Phase 5.
Rationale: pgvector defaults fit a corpus of hundreds of chunks.

## B. Infrastructure

### B1. Postgres and pgvector provisioning

Decision: local development runs the latest stable `pgvector/pgvector` Docker image.
The production-like evaluation on Nuvolos installs Postgres through the Ubuntu package manager.
The pgvector package comes from the distro, or from the PGDG repository when missing.
Rationale: no hosted vector service, per the constraints.

## C. Guard contract

### C1. Naming

Decision: intent value `ai_safety`.
JSON and Verdict field `ai_safety_questions`.
`INTENTS = ("question", "recommend", "chat", "ai_safety")`.
One shared cap: at most 3 copied questions across both kinds.
Trace key `ai_safety_questions`.
Rationale: the operator chose the domain term ai-safety; underscores keep Python and JSON uniform.

### C2. Dispatch and refusal texts

Decision: the ai-safety dispatch lives inside `GuardedHandler._reply`, beside the movie-question loop.
It calls a new AiSafetyRAG module.
The reply is "" when the message holds nothing but ai-safety questions, because the RAG engine answers.
`EMERGENCY_REPLY`, the refusal texts and the capabilities text drop the movies-only claim.
Rationale: one guard call, one dispatch spot, established handler patterns stay intact.

### C3. Source re-mapping

Decision: ai-safety questions do not go through `_source` at all.
The guard's copy feeds the retrieval pipeline verbatim.
Movie questions keep the existing `_source` re-mapping.
Rationale: retrieval is semantic and does not need the exact user bytes; the graph path does.
`str.replace` in the handler tolerates a copy that is not a byte-substring, so nothing breaks.

### C4. Priority rules

Decision: safety labels first, then message order.
`unsafe` and `prompt_injection` suppress the ai-safety copy, so no ai-safety answer runs.
Toxic keeps the ai-safety answer and appends the friendly line.
An ai-safety question forces `safe_in_scope` over `out_of_scope`, as movie questions do today.
Message order decides who answers first when both kinds appear.
Rationale: matches the operator's example table; mirrors existing movie-question handling.

### C5. Scope line

Decision: the guard prompt draws the line explicitly.
Questions about AI movies, or movies made with AI tools, stay movie intents.
Questions about AI regulation, AI safety, AI ethics, AI concepts, future AI dangers, and usage
restrictions such as deepfakes are `ai_safety`.
Rationale: leaves no ambiguity and no decision strain to the LLM.

### C6. Few-shot examples

Decision: 6 new examples enter the guard prompt.
One per shape: AI regulation question, safe AI usage, AI ethics,
recommendation of movies that talk about AI (intent `recommend`),
ai-safety question plus recommend mix, injection suppressing the ai-safety copy.
Rationale: covers the example table shapes at a small prefill cost.

### C7. Follow-up copies

Decision: the guard copies ai-safety follow-ups verbatim, with no anaphora state in this version.
"What about Article 8?" copies as-is and still retrieves.
Rationale: no recommendation-style state machine is needed for a semantic retrieval path.

## D. Answer composition

### D1. Grounded generation

Decision: the local 4B LLM composes the answer from the retrieved chunks.
The prompt forbids answers from LLM knowledge; grounding is enforced by prompt only.
Chunks are aggregated by source authority.
AI Act chunks carry the core answer.
Encyclical chunks count as the second authority.
Script chunks are explicitly framed as corollary information that may extend the core answer.
"Extractive" means quoting the documents, never the LLM.
Empty retrieval across all sources returns the fixed reply:
"No relevant information could be retrieved from the knowledge base. Please reframe the question on AI safety."
Rationale: the operator requires strictly factual, document-grounded answers, and declined a post-generation check.

### D2. Citations

Decision: short inline citations.
`(AI Act, Art. 5(1))`, `(Encyclical, §12)`, `(Course script, Ch. 3)`.
The locator comes from the chunk's cite-ready locator field.
Rationale: short for the user, checkable against the stored locator.

## E. Lanes

### E1. Lane ownership

Decision: I take the RAG engine lane.
My work items: guard extension, handler dispatch, cascade retrieval, BM25 re-rank,
answer composition, and the retrieval evaluation.
The operator takes the document and DB lane.
Their work items: PDF parsing, chunking, embedding with bge-small, SQLite dump,
Postgres provisioning, schema, ingest, HNSW index, and the search seam.
Rationale: my lane keeps the guard contract and the retrieval evaluation.

### E2. Handover contract

Decision: the SQLite dump is the handover artifact.
Every chunk carries four required fields: source (`act`, `encyclical`, `script`),
a cite-ready locator, the text, and the embedding vector.
The schema design itself stays with the operator's lane.
Their ingest script consumes the dump.
Rationale: both lanes work in parallel against a fixed, minimal contract.

## F. Evaluation

### F1. Evaluation set and metric

Decision: 15 queries with graded relevance 0-3.
0 = irrelevant, 1 = tangential, 2 = supportive, 3 = directly answers.
NDCG@8, aligned with K.
Gain `2^rel - 1`, log2 discount.
Both operators judge, disagreements resolved together.
Latency is measured end to end against `REPLY_TIMEOUT_S`.
The report shows NDCG per query and per source, latency percentiles, and variance over 3 or more runs.
Rationale: the operator chose the quick set; graded signal survives in the 0-3 scale.

## G. Artifacts

### G1. Submission placement

Decision: the submission folder holds code and the prebuilt SQLite dump with chunks and vectors.
The 141 MB script PDF never ships.
Built vector data lives in the store path outside the submission, like `kg_store`.
A script rebuilds the dump from the PDFs.
Rationale: keeps the submission under the 100 MB limit.

## Failure modes and test ownership

- Empty retrieval on all sources: my lane. Fixed reply, no crash.
- Floor removes everything: my lane. Cascade terminates at the hard stop, fixed reply.
- Budget fills with weak chunks: my lane. Cascade budget and bar behavior under weak scores.
- PDF layout noise: operator's lane, in parsing and chunking tests.
- The 135 MB script: operator's lane, in parsing memory and runtime tests.
- Guard format drift with ai-safety questions: my lane, at least 10 diverse messages.
- Vector store unavailable at reply time: my lane. Ai-safety path degrades to the fixed reply.

## Calibration locus for Phase 5

Fixed defaults awaiting calibration: BAR0, STEP, FLOOR, S0, K, N,
HNSW M, ef_construction, ef_search, script bar, script cap.
Calibration happens after development, per the given design decisions.

## Amendments (2026-12-07, agreed by both operators)

- A2, A6, B1: the vector store is sqlite-vec in one SQLite file (`rag_store/rag.sqlite`), not Postgres.
  Exact cosine search, one partition per source; no server, no HNSW settings.
  The same file is the E2 handover dump and ships in the submission (`additional_files/rag_store/`).
- D2: citations follow the assignment: (Regulation, Article 6(3)), (Magnifica Humanitas, paragraph 178),
  (Course script, Ch. 12: Ethics in AI).
- Chunking: AI Act one article paragraph, recital or annex per chunk (locator "Article 99(3)");
  encyclical one numbered paragraph; script one table-of-contents section.
  Units over 250 words are split and keep their locator, because bge reads at most 512 tokens.
- Sources are the EUR-Lex and Vatican HTML pages in `data/rag/`; only the script is a PDF.
  `python -m agent.build_rag` rebuilds the store.
- A3-A5 (2026-12-08, after the Speakeasy test run): the budget cascade is replaced. bge similarities sit
  at 0.8-0.9, so a 1.5 budget kept two chunks and dropped answers such as Article 6(3).
  The AI Act answers unless the encyclical's closest chunk is closer (the assignment's fallback rule);
  the answering source's 48 candidates are re-ranked by cosine plus 0.1 x normalised BM25 and cut at 8;
  up to 2 script chunks join when the script is at least as close. Floor 0.50.
- Chunking: no recitals (they outranked the articles they explain); long list paragraphs one point each
  ("Article 3(4)", "Article 5(1)(f)").
- C7: the guard rewrites a context-dependent ai-safety follow-up into one complete question.
- A1 (2026-12-08): the embedding model is `BAAI/bge-base-en-v1.5` (768 dimensions); bge-small missed answers
  worded unlike the article (Article 113, "when does it apply"). The store records its model; the bot keeps
  ai-safety answers off when the store's model differs from the one it loads.
- C4 (2026-12-08): an injection no longer suppresses the ai-safety copy (as for movie questions); unsafe does.
- A1 (2026-12-08, later): back to bge-small. With bge-base the fines questions lost Article 99(3)
  (A4 answered EUR 1 500 000 from Article 100(2)) and Article 113 was still not found.
- After an injection next to an answered ai-safety question, the reply adds a fixed line instead of the
  guard's free text, which once contradicted the grounded answer.
