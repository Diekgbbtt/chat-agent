# AI-safety RAG: component map and lane plans (Phase 3)

Status: agreed lane split from the Phase 1 rounds.
My lane: the RAG engine.
The second operator's lane: documents and the vector database.
Both operators run the quality assessment in Phase 5.

## Components

Each component lists its single responsibility, its interface, its owner, and its dependencies.

### 1. Guard module (modified)

- Responsibility: one LLM call labels the message, copies out question lists, writes the reply.
- Interface: `check(text, history)` returning the verdict.
- Owner: my lane.
- Modification: `ai_safety` intent, `ai_safety_questions` field, scope line, six examples, widened emergency reply.
- Depends on: the LLM module.

### 2. Guarded handler (modified)

- Responsibility: dispatch each verdict part to its path and join the reply parts.
- Interface: `handle(text, session, trace)` returning the reply.
- Owner: my lane.
- Modification: ai-safety loop beside the movie-question loop, message order respected, widened capabilities text.
- Depends on: guard module, AiSafetyRAG, planner, recommender.

### 3. AiSafetyRAG module (new)

- Responsibility: turn one ai-safety question into a grounded, cited reply.
- Interface: `answer(question, trace)` returning the reply text.
- Owner: my lane.
- Deep module: keyword extraction, question embedding, two-source cascade, script retrieval, BM25 re-rank, top-K cut, grounded composition, citations, empty-retrieval fallback, deadline checks.
- Depends on: VectorStore seam, Embedder, LLM, config.

### 4. Cascade selector (internal)

- Responsibility: select the kept chunks from per-source candidate lists under bar, floor, and budget.
- Interface: pure function, candidates plus parameters in, kept chunks out.
- Owner: my lane.
- Tested directly at its internal seam; not part of any external interface.
- Depends on: nothing but its parameters.

### 5. Embedder module (new)

- Responsibility: embed a text into the pinned vector space, model loaded once.
- Interface: `embed(text)` returning a vector.
- Owner: my lane owns the runtime adapter; the DB lane calls it at build time for chunks.
- Depends on: the pinned embedding model, config.

### 6. VectorStore seam (new, shared)

- Responsibility: per-source ANN search over the chunk vectors.
- Interface: `search(source, vector, n)` returning scored chunks with source, locator, text, similarity.
- Adapters: the Postgres/pgvector adapter (DB lane), the in-memory adapter (tests, owned by my lane, reusable by the DB lane).
- Owner: seam contract shared; adapters as stated.
- Depends on: Postgres with pgvector, config.

### 7. PDF parsing and chunking chain (new)

- Responsibility: turn the three PDFs into chunks under the settled chunking rules.
- Interface: chunks with source, locator, text.
- Owner: DB lane.
- Depends on: the raw PDFs.
- Tests own PDF layout noise and the 135 MB script.

### 8. Dump and ingest chain (new)

- Responsibility: persist chunks plus vectors as the SQLite dump, and load the dump into Postgres.
- Interface: one dump file with the four-field contract; one ingest command.
- Owner: DB lane.
- Depends on: chunking chain, Embedder, Postgres.

### 9. Config module (extended)

- Responsibility: carry every new setting with environment overrides.
- Owner: shared. My lane adds the retrieval settings; the DB lane adds the store and index settings.
- Depends on: environment, `.env` fallback.

### 10. Evaluation runner (new)

- Responsibility: measure NDCG@8, latency, and variance for the retrieval path.
- Interface: runner over the 15-query JSONL with graded judgments.
- Owner: my lane.
- Depends on: VectorStore seam, Embedder, judgment JSONL, config.

## Relationships

Logical dependencies, in call order at reply time:

```
message -> guarded handler -> guard -> verdict
                        |            |- movie questions -> planner -> graph
                        |            |- recommend -> recommender
                        |            `- ai_safety questions -> AiSafetyRAG -> VectorStore
                        |                                                  `- Embedder
                        `- joined parts -> reply
```

Data dependencies, in build and runtime order:

```
raw PDFs -> chunks -> chunk vectors -> SQLite dump -> Postgres store -> search seam
question -> keywords + vector -> cascade -> matched chunks -> BM25 re-rank -> top-K
top-K chunks -> grounded generation -> cited reply
dump -> judgment alignment -> NDCG
```

The two lanes meet at exactly two contracts:

1. The VectorStore seam: `search(source, vector, n)` with the four-field scored chunk.
2. The SQLite dump: four required fields per chunk.

Both contracts freeze with this map.
Changes need both operators.

## Lane 1: DB lane (second operator), ordered work items

1. Provision local development Postgres with pgvector through the stable pgvector Docker image, and write the startup command down.
2. Parse the three PDFs with layout noise handling and a memory-safe path for the 135 MB script, with tests for both.
3. Chunk per the settled rules: AI Act one article, one annex, and the acknowledgements per chunk; encyclical one paragraph per chunk; script one chapter per chunk, text only, skipping forewords, acknowledgements, references, and bibliography. Tests for the rules.
4. Embed all chunks with the pinned bge-small-en-v1.5, model id and revision recorded.
5. Build the SQLite dump with the four required fields per chunk, plus a rebuild script.
6. Create the schema, the ingest command from the dump, and the HNSW indexes with settings-driven M and ef_construction.
7. Implement the Postgres adapter at the VectorStore seam, ef_search from settings, and a defined unavailable-store behavior.
8. Provision the production-like Postgres on Nuvolos through the system package manager, load the dump, build the indexes.
9. Extend the submission build so the folder holds the dump and never the script PDF, and verify the 100 MB limit.

## Lane 2: RAG engine lane (my lane), ordered work items

1. Extend the guard contract: scope line, six examples, intent and field parsing, shared cap, widened emergency reply. Test-first.
2. Define the VectorStore seam and build the in-memory adapter plus the fake embedder fixtures. Test-first.
3. Implement the cascade selector as a pure function with tests for every numeric edge case. Test-first.
4. Implement the runtime Embedder adapter and wire the retrieval settings. Test-first.
5. Implement the AiSafetyRAG retrieval: keyword extraction, question embedding, cascade, script retrieval, BM25 re-rank, top-K cut. Test-first.
6. Implement the composition: grounded generation prompt, authority framing, citations, empty-retrieval reply, deadline checks. Test-first.
7. Wire the handler dispatch: ai-safety loop beside the movie loop, message order, labels and trace keys. Test-first.
8. Add the guard drift tests: at least 10 diverse messages including all five brief examples, without format drift.
9. Build the evaluation runner on the NDCG@8 and latency design, tested on crafted rankings. Test-first.
10. Build the 15-query evaluation set with graded judgments together with the DB lane operator.
11. Run the Phase 5 evaluation and produce the calibration change list.

## Sequencing across lanes

- The DB lane can start immediately: items 1 to 5 need nothing from my lane.
- My items 1 to 4 need nothing from the DB lane.
- My items 5 and 6 consume the in-memory adapter, so they also start before the store exists.
- Integration happens when the Postgres adapter and the dump exist: my retrieval runs against the real store.
- The evaluation set building (my item 10) needs the chunk locators from the DB lane's dump.
