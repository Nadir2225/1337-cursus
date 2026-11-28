*This project has been created as part of the 42 curriculum by nel-ouad.*

# RAG against the machine

## Description

A retrieval-augmented generation (RAG) system that answers technical questions about
the [vLLM](https://github.com/vllm-project/vllm) codebase (version `0.10.1`), using only
what it can find in that codebase.

The goal of the project is to build the whole RAG pipeline from the ground up rather than
calling a framework that hides it: the corpus is chunked by a hand-written recursive
character splitter, indexed with sparse lexical retrieval (BM25), and the retrieved spans
are injected into a prompt for a small local LLM that is instructed to answer *only* from
them. Every retrieved source is reported as an exact `(file_path, first_character_index,
last_character_index)` triple, so an answer can always be traced back to the precise
characters it came from.

The pipeline is exposed as a single CLI with five subcommands — `index`, `search`,
`search_dataset`, `answer`, `answer_dataset` and `evaluate` — covering ingestion,
retrieval, generation and offline evaluation against a labelled question set.

Corpus at a glance:

| | |
|---|---|
| Source | `vllm-0.10.1` (36 MB) |
| Indexed files | 1 965 (`.py` 1 759, `.md` 178, `.txt` 28) |
| Chunks produced | 13 204 (at the default 2 000-character budget) |
| Index size on disk | 11 MB |
| Evaluation set | 199 labelled questions (100 docs, 99 code) |

---

## System architecture

The pipeline is split into four stages that communicate only through files on disk, so any
stage can be re-run on its own without replaying the ones before it.

```
                        ┌──────────────────────────────────────┐
  data/raw/vllm-0.10.1  │  1. INDEXING   (src/indexer.py)      │
  ───────────────────▶  │                                      │
     1 965 source       │  rglob .py/.md/.txt                  │
     files              │        │                             │
                        │        ▼                             │
                        │  recursive_splitting.split()         │
                        │  (src/recursive_splitting.py)        │
                        │        │                             │
                        │        ▼  13 204 Chunk(first, last,  │
                        │           content)                   │
                        │  bm25s.tokenize()                    │
                        │        │                             │
                        │        ▼                             │
                        │  BM25.index() ──▶ BM25.save()        │
                        └──────────────────┬───────────────────┘
                                           │
                                  data/processed/
                                  ├── *.csc.index.npy  (sparse term matrix)
                                  ├── vocab.index.json (term → column)
                                  ├── params.index.json(k1, b, method)
                                  └── corpus.jsonl     (MinimalSource per chunk)
                                           │
                        ┌──────────────────┴───────────────────┐
         query          │  2. RETRIEVAL  (src/search.py)       │
  ───────────────────▶  │                                      │
                        │  BM25.load(load_corpus=True)         │
                        │  bm25s.tokenize(query, stopwords=en) │
                        │  retrieve(k) ──▶ top-k chunk ids     │
                        │        │                             │
                        │        ▼  list[MinimalSource]        │
                        └──────────────────┬───────────────────┘
                                           │
                 ┌─────────────────────────┴──────────────────────┐
                 ▼                                                ▼
   ┌───────────────────────────────┐              ┌───────────────────────────────┐
   │ 3. AUGMENTATION + GENERATION  │              │ 4. EVALUATION                 │
   │    (src/augmentation.py,      │              │    (src/evaluation.py)        │
   │     src/answer.py,            │              │                               │
   │     src/llm_sdk.py)           │              │  compare retrieved_sources    │
   │                               │              │  against the dataset's gold   │
   │  re-read each span from disk  │              │  span (IoU ≥ 0.05 on the      │
   │        │                      │              │  same file)                   │
   │        ▼                      │              │        │                      │
   │  [Source i] blocks + system   │              │        ▼                      │
   │  rules + question             │              │  Recall@1 / @3 / @5 / @10     │
   │        │                      │              └───────────────────────────────┘
   │        ▼                      │
   │  Qwen3-0.6B chat template     │
   │  → encode → generate(500)     │
   │  → decode (prompt stripped)   │
   │        │                      │
   │        ▼  grounded answer     │
   └───────────────────────────────┘
```

### Components

| Component | File | Responsibility |
|---|---|---|
| CLI entry point | `src/__main__.py` | `argparse` subcommands, dispatches to the stages |
| Indexer | `src/indexer.py` | Walks the corpus, chunks, tokenizes, builds and persists the BM25 index |
| Splitter | `src/recursive_splitting.py` | Hand-written recursive character splitter with offset tracking and overlap merging |
| Retriever | `src/search.py` | Loads the index, scores a query, returns top-*k* `MinimalSource` spans |
| Augmentation | `src/augmentation.py` | Re-reads spans from disk and assembles the grounded prompt |
| Generation | `src/answer.py`, `src/llm_sdk.py` | Chat templating, tokenization, generation and decoding with Qwen3-0.6B |
| Evaluation | `src/evaluation.py` | Recall@k against the labelled dataset |
| Data models | `src/models/` | Pydantic schemas (`MinimalSource`, `Chunk`, `RagDataset`, `StudentSearchResults`, …) |

A deliberate property of the design: **chunk text is never stored in the index.** Only the
`(file_path, first_character_index, last_character_index)` triple is persisted in
`corpus.jsonl`; the augmentation stage re-opens the file and slices those exact characters
back out. This keeps the index small, makes every citation verifiable by construction, and
means the stored spans are the same objects the evaluator compares against.

---

## Chunking strategy

Chunking lives in `src/recursive_splitting.py` and runs in three passes.

### 1. Language-aware separator priority

Each file is assigned a language from its extension, and each language has an ordered list
of separators, from the most semantically meaningful to the most brutal:

```python
Language.PYTHON → ["\nclass ", "\ndef ", "\n\tdef ", "\n\n", "\n", " ", ""]
Language.TEXT   → ["\n\n", "\n", " ", ""]           # .md and .txt
```

Python is split on class and top-level/indented function boundaries first, so a chunk tends
to begin at a definition instead of in the middle of a body. Markdown and text fall back to
paragraph-first splitting.

### 2. Recursive descent until everything fits

`recursive_splitting()` picks the highest-priority separator that actually occurs in the
text, splits on it, then recurses **only into the pieces that are still larger than the
chunk budget** — each time with the remaining (weaker) separators. The empty separator `""`
is the terminal case: it splits character by character, which guarantees termination even
for a 10 000-character line with no whitespace (minified files, long base64 blobs, generated
tables).

Every `Chunk` carries `first_index` / `last_index` offsets that are propagated through the
recursion via a `start_index` argument, so a chunk's offsets always refer to the **original
file**, never to the intermediate fragment it was cut from.

### 3. Greedy merge with overlap

Recursive splitting alone produces many tiny fragments (a single `def`, a single line).
`merge_chunks()` walks them in order and greedily concatenates neighbours while the result
stays within the budget. When adding the next fragment would overflow, the current chunk is
emitted and the next one starts with up to `overlap` characters copied from the tail of the
chunk just emitted — so a fact sitting on a chunk boundary still appears whole in one of the
two chunks.

The overlap is `min(100, chunk_size // 5)`, and it is clamped per chunk: if
`overlap + len(next_fragment)` would exceed the budget, the overlap shrinks to fit rather
than letting the chunk grow past it. Measured on the real corpus at `chunk_size=2000`:

| Metric | Value |
|---|---|
| Chunks | 13 204 |
| Mean chunk length | 1 610 characters |
| Median chunk length | 1 759 characters |
| Max chunk length | 2 000 characters |
| Chunks over budget | 0 % |

The merge pass is what makes the budget a real ceiling while keeping chunks close to it —
the average chunk fills 80 % of its allowance, which matters because BM25 penalises
documents that are long relative to the corpus average.

---

## Retrieval method

### Algorithm

Retrieval is **sparse lexical BM25** (Okapi BM25 via [`bm25s`](https://github.com/xhluca/bm25s)),
not dense embeddings. For a tokenized query `Q` and a chunk `D`, the score is the sum over
query terms of

```
score(D, Q) = Σ  IDF(qᵢ) ·  f(qᵢ, D) · (k₁ + 1)
             qᵢ∈Q          ───────────────────────────────────────────
                           f(qᵢ, D) + k₁ · (1 − b + b · |D| / avgdl)
```

where `f(qᵢ, D)` is the term frequency in the chunk, `|D|` its length, `avgdl` the mean chunk
length, and `IDF(qᵢ)` the inverse document frequency of the term. The three ingredients:
rare terms score higher (IDF), repeated terms saturate rather than scale linearly (the `k₁`
term), and long chunks are discounted (the `b · |D| / avgdl` term). The project uses the
`bm25s` defaults (`k₁ = 1.5`, `b = 0.75`, Lucene variant), persisted in
`data/processed/params.index.json`.

### Ranking mechanism

At index time the 13 204 chunks are tokenized and stored as a sparse CSC matrix of
precomputed term-document scores — `bm25s` does the BM25 arithmetic *once*, at indexing, so
query time is reduced to looking up the columns of the query's terms and summing them. At
query time:

1. The query is tokenized with English stopword removal (`stopwords='en'`).
2. Each remaining term's column is fetched from the sparse matrix.
3. The columns are summed per chunk to produce the final score.
4. The top *k* chunk ids are selected and mapped back through `corpus.jsonl` to
   `MinimalSource` spans, in descending score order.

There is no re-ranking stage, no query expansion and no hybrid fusion: the BM25 score *is*
the final ranking. The ordering matters because Recall@1 is measured on the single
highest-scoring chunk.

### Why sparse and not dense

For this corpus the questions are overwhelmingly about *exact identifiers* —
`/v1/load_lora_adapter`, `--max-model-len`, `FusedMoEActivationFormat`, `fused_batched_moe.py`.
These are long, rare, high-IDF tokens that BM25 matches exactly and that a general-purpose
sentence embedding tends to smear into a nearby but wrong neighbourhood. BM25 also needs no
GPU, no model download, and rebuilds the entire index in under four seconds, which made the
chunking ablation below cheap enough to actually run.

---

## Performance analysis

### Recall@k

Measured with `src/evaluation.py` on the two public labelled sets, retrieving `k=10` at the
default `chunk_size=2000`. A retrieved span counts as a hit when it is in the same file as
the gold span and overlaps it with an Intersection-over-Union of at least 0.05.

| Dataset | Questions | Recall@1 | Recall@3 | Recall@5 | Recall@10 |
|---|---|---|---|---|---|
| `dataset_docs_public` | 100 | **65.0 %** | 80.0 % | 85.0 % | **90.0 %** |
| `dataset_code_public` | 99 | **38.4 %** | 49.5 % | 58.6 % | **62.6 %** |
| Macro average | 199 | 51.7 % | 64.8 % | 71.8 % | 76.3 % |

The gap between the two sets is the single most informative result here. Documentation
questions are answered correctly at rank 1 about two thirds of the time, because prose
repeats the vocabulary of the question it answers — a question about loading LoRA adapters
and the markdown section that documents it share the words *LoRA*, *adapter*, *endpoint*.
Code questions are much harder for a lexical retriever: the question is asked in English
("what activation formats does the fused batched MoE layer return") while the answer is
written in Python (`activation_formats`, `FusedMoEActivationFormat.BatchedExperts`), and the
terms that would bridge the two are either absent or diluted across hundreds of chunks that
mention the same identifiers. Retrieval also competes against near-duplicates: vLLM contains
many structurally identical layer and kernel files, so the correct chunk is frequently *in*
the top 10 but not at rank 1 — which is exactly the shape of the code column (38.4 % → 62.6 %).

The diminishing returns from @5 to @10 (85 → 90 docs, 58.6 → 62.6 code) also tell us the
remaining misses are not ranking failures but retrieval failures: for roughly 10 % of docs
questions and 37 % of code questions the gold chunk never enters the candidate set at all,
and no amount of re-ranking would recover it.

### Chunk size ablation

The whole pipeline was re-run end to end at four chunk budgets:

| `chunk_size` | Chunks | docs @1 | docs @5 | docs @10 | code @1 | code @5 | code @10 |
|---|---|---|---|---|---|---|---|
| 500 | 60 006 | 61.0 % | 76.0 % | 85.0 % | 30.3 % | 44.4 % | 54.5 % |
| 1 000 | 27 560 | 59.0 % | 86.0 % | **91.0 %** | 33.3 % | 57.6 % | 62.6 % |
| **2 000** (default) | 13 204 | **65.0 %** | 85.0 % | 90.0 % | 38.4 % | 58.6 % | 62.6 % |
| 4 000 | 6 701 | 57.0 % | 82.0 % | 86.0 % | **42.4 %** | **65.7 %** | **66.7 %** |

Two opposing trends, and they are the central trade-off of the project:

- **Documentation peaks in the middle.** 500-character chunks fragment a markdown section
  into pieces that each carry too few of the question's terms; 4 000-character chunks dilute
  the matching terms across so much text that BM25's length normalisation penalises exactly
  the chunk that holds the answer. 1 000–2 000 is the sweet spot.
- **Code improves monotonically with size.** Every increase helps (30.3 % → 42.4 % at
  rank 1), because a larger window is more likely to capture a whole class together with its
  imports, decorators and docstring — and the docstring is usually the only English text in
  the file, which is what the English question can actually match against.

`2 000` is kept as the default because it is the best single compromise: it is within one
point of the best docs score at every *k* while capturing most of code's gains over the
small-chunk settings. A production system would index both granularities and merge, or
dispatch per file type — docs at 1 000, code at 4 000 — which the ablation suggests would
reach roughly 91 % / 66.7 % at *k*=10.

### Runtime

Measured on an Apple Silicon laptop, CPU only:

| Operation | Time |
|---|---|
| Full indexing (1 965 files → 13 204 chunks) | **3.6 s** (chunking ~0.4 s, tokenizing ~0.4 s) |
| Index load | ~1.3 s |
| Single query, warm index | **~24 ms** |
| 100 queries (`search_dataset`, incl. load) | 3.7 s |
| One generated answer (Qwen3-0.6B, 500 max new tokens) | ~32 s |

Retrieval is effectively free; generation dominates the end-to-end latency by three orders
of magnitude. That asymmetry is why `search_dataset` and `answer_dataset` are separate
commands: retrieval quality can be iterated on in seconds, and the expensive generation pass
is only run once over already-retrieved spans.

---

## Design decisions

**Offsets instead of stored text.** The index stores only
`(file_path, first_character_index, last_character_index)`. Citations are verifiable by
construction, the index stays at 11 MB, and the corpus can never drift out of sync with its
own copy of the text. The cost is that the corpus directory must remain present and
unmodified after indexing — the system reads from it again at answer time.

**A hand-written splitter instead of LangChain's.** `src/indexer2.py` is kept in the
repository as the reference implementation built on
`RecursiveCharacterTextSplitter.from_language()`. `src/indexer.py` — the one actually wired
to the CLI — calls the project's own `split()` instead. Writing it by hand was the point of
the exercise, and it also made offset handling explicit: LangChain's `add_start_index`
reports a start index but the end has to be reconstructed from `len(page_content)`, whereas
`Chunk` carries both bounds through every level of the recursion.

**Sparse BM25 instead of dense embeddings.** No embedding model, no vector store, no GPU; a
4-second full rebuild, and exact matching on the rare identifiers these questions are made
of. The accepted cost is zero semantic generalisation — a question phrased without any of
the corpus's vocabulary cannot be answered, which is visible in the code column of the
recall table.

**Asymmetric stopword handling.** The corpus is tokenized with `stopwords=None` (nothing is
dropped from the index), while queries are tokenized with `stopwords='en'`. Keeping
stopwords in the index costs little and preserves tokens that are stopwords in English but
meaningful in code (`not`, `in`, `is`, `with`); dropping them from the query prevents
"what", "the" and "does" from contributing noise to the score.

**Markdown treated as plain text.** `Language.TEXT` is used for both `.md` and `.txt`,
splitting on paragraphs rather than on `#` heading levels. Heading-aware splitting would
produce cleaner sections, but vLLM's docs mix prose, fenced code blocks and tables under a
single heading, and the paragraph-first fallback keeps fenced blocks intact more often than
header splitting did.

**IoU-based span matching at 0.05.** A retrieved chunk and a gold chunk almost never share
exact boundaries, since the gold spans were produced by a different chunker. Rather than
requiring equality, `MinimalSource.__eq__` computes Intersection-over-Union over the two
character ranges within the same file and accepts anything at or above 0.05. The threshold
is deliberately loose: it credits a chunk that genuinely contains the answer even when it is
four times larger than the gold span, which is the behaviour that matters for whether the
LLM can answer.

**A separate retrieval pass and generation pass.** `search_dataset` writes
`StudentSearchResults.json`; `answer_dataset` consumes it and writes
`StudentSearchResultsAndAnswer.json`. Because retrieval is ~24 ms and generation is ~32 s,
coupling them would have made every chunking experiment an overnight job.

**Strict grounding prompt.** `src/augmentation.py` hard-codes eleven numbered rules that
forbid outside knowledge, require technical details (commands, flags, paths, versions) to be
reproduced verbatim, require `[Source n]` citations, and mandate the exact sentence *"I could
not find the answer in the provided sources."* when nothing retrieved is relevant. With a
0.6B model this explicitness is not optional: without it, the model answers confidently from
its pretraining whenever retrieval fails, which is the worst possible failure mode for a
system whose entire promise is traceability.

---

## Challenges faced

**Offset drift through the recursion.** The first version of the splitter returned correct
chunk *text* but offsets that pointed at the wrong characters, because each recursive call
computed indices relative to the fragment it received rather than to the original file. Since
the evaluator compares spans — not text — every chunk was scored as a miss and recall read
0 %. The fix was to thread an explicit `start_index` through `split_text()` and
`recursive_splitting()` and add it to every index at construction time, so offsets are
absolute at every depth.

**Overlap breaking the size guarantee.** Adding overlap naively (always prepend `overlap`
characters to the next chunk) silently pushed chunks past the budget whenever the next
fragment was already near the limit. `merge_chunks()` now computes a per-chunk
`this_overlap = chunk_size - len(next_fragment)` when the full overlap would overflow, and
drops the overlap entirely when there is no room — which is why the measured maximum chunk
length is exactly 2 000 and 0 % of chunks exceed it.

**Non-terminating splits on pathological files.** A file containing a single enormous line
with no separator at all made the recursion bottom out with an unsplittable fragment still
larger than the budget. Terminating the separator list with `""` — which splits character by
character — guarantees the recursion always reaches fragments of length 1.

**Code recall far below docs recall.** The first full evaluation showed docs at 90 % @10 and
code at 54 % @10, and the instinct was that the retriever was broken. The chunk-size ablation
showed otherwise: code recall rises monotonically with chunk size while docs recall peaks and
falls, which identified the real cause as a vocabulary mismatch between English questions and
Python identifiers, not a bug. That reframed the problem from "fix the retriever" to "choose a
chunk budget", and is what the default of 2 000 is based on.

**Prompt leakage in the generated output.** `model.generate()` returns the prompt followed by
the completion, so the first answers echoed the entire system prompt and all *k* sources back
at the user. `generate_answer()` now slices `generated[:, prompt_length:]` before decoding,
keeping only the newly generated tokens.

**Known limitation.** `answer_dataset` currently stops after the first two questions (a
development guard left in `src/answer.py`); run `answer` per question, or remove that guard,
for a full generation pass.

---

## Instructions

### Requirements

- Python **3.10+**
- No GPU required (generation runs on CPU)
- ~2 GB of disk for the Qwen3-0.6B weights, downloaded on first `answer` call

### Installation

With [uv](https://github.com/astral-sh/uv) (recommended — `uv.lock` is committed):

```bash
uv sync
```

Or with a plain virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install "bm25s>=0.3.16" "langchain-text-splitters>=1.1.3" \
            "torch>=2.14.1" "tqdm>=4.70.1" "transformers>=5.20.2" pydantic
```

The corpus is expected at `data/raw/vllm-0.10.1/` and is committed with the repository, so
no download step is needed.

All commands below are run from the repository root as `python -m src <command>`
(prefix with `uv run` if you installed with uv).

### CLI reference

| Command | Arguments | Description |
|---|---|---|
| `index` | `--max_chunk_size` (default `2000`) | Chunks the corpus and builds the BM25 index in `data/processed/` |
| `search` | `query`, `--k` (default `5`) | Prints the top-*k* spans for one query |
| `search_dataset` | `-dataset_path`, `--k`, `-save_directory` | Retrieves for every question in a dataset → `StudentSearchResults.json` |
| `answer` | `query`, `--k` (default `5`) | Retrieves, then generates a grounded answer |
| `answer_dataset` | `-student_search_results_path`, `-save_directory` | Generates answers for saved retrieval results → `StudentSearchResultsAndAnswer.json` |
| `evaluate` | `-student_search_results_path`, `-dataset_path` | Reports Recall@1/@3/@5/@10 |

Note the flag convention inherited from the CLI: dataset and path arguments take a **single**
dash (`-dataset_path`), tuning arguments take two (`--k`).

---

## Example usage

### 1. Build the index

```bash
$ python -m src index --max_chunk_size 2000
Chunking:   100%|##########| 1965/1965 [00:00<00:00, 4806 file/s]
Tokenizing: 100%|##########| 13204/13204 [00:00<00:00, 36350 chunk/s]
Ingestion complete! Indices saved under data/processed/
```

### 2. Retrieve sources for a single question

```bash
$ python -m src search "How do I serve a model with the OpenAI-compatible API server?" --k 3
data/raw/vllm-0.10.1/examples/online_serving/openai_transcription_client.py [0:717]
data/raw/vllm-0.10.1/examples/online_serving/prompt_embed_inference_with_openai_client.py [0:936]
data/raw/vllm-0.10.1/docs/deployment/frameworks/chatbox.md [0:896]
```

Each line is `file_path [first_character_index:last_character_index]` — slice the file at
those offsets to read exactly what the retriever matched.

### 3. Generate a grounded answer

```bash
$ python -m src answer "What HTTP endpoint is used to dynamically load a LoRA adapter in vLLM?" --k 3
answer: The HTTP endpoint used to dynamically load a LoRA adapter in vLLM is `/v1/load_lora_adapter`.
```

### 4. Retrieve over a whole dataset

```bash
$ python -m src search_dataset \
      -dataset_path datasets/UnansweredQuestions/dataset_docs_public.json \
      --k 10 \
      -save_directory results/docs
Saved student_search_results to results/docs/StudentSearchResults.json
```

### 5. Evaluate retrieval quality

```bash
$ python -m src evaluate \
      -student_search_results_path results/docs/StudentSearchResults.json \
      -dataset_path datasets/AnsweredQuestions/dataset_docs_public.json
=================================
Questions evaluated: 100
Recall@1: 0.65 (65.0%)
Recall@3: 0.8 (80.0%)
Recall@5: 0.85 (85.0%)
Recall@10: 0.9 (90.0%)
```

### 6. Generate answers for a retrieved dataset

```bash
$ python -m src answer_dataset \
      -student_search_results_path results/docs/StudentSearchResults.json \
      -save_directory results/docs
Loaded 100 questions ... Processed 2 of 100 questions
Saved student_search_results_and_answer to results/docs/StudentSearchResultsAndAnswer.json
```

### Full reproduction of the reported scores

```bash
python -m src index --max_chunk_size 2000
for kind in docs code; do
  python -m src search_dataset \
    -dataset_path "datasets/UnansweredQuestions/dataset_${kind}_public.json" \
    --k 10 -save_directory "results/${kind}"
  python -m src evaluate \
    -student_search_results_path "results/${kind}/StudentSearchResults.json" \
    -dataset_path "datasets/AnsweredQuestions/dataset_${kind}_public.json"
done
```

---

## Project structure

```
.
├── README.md
├── pyproject.toml              # dependencies (bm25s, transformers, torch, tqdm)
├── uv.lock
├── data/
│   ├── raw/vllm-0.10.1/        # the corpus (1 965 indexed .py/.md/.txt files)
│   └── processed/              # BM25 index + corpus.jsonl (produced by `index`)
├── datasets/
│   ├── AnsweredQuestions/      # questions + gold answers + gold source spans
│   └── UnansweredQuestions/    # questions only (retrieval / generation input)
├── moulinett/                  # 42 evaluation binaries (ubuntu, fedora)
└── src/
    ├── __main__.py             # CLI
    ├── indexer.py              # ingestion pipeline (custom splitter)
    ├── indexer2.py             # reference ingestion pipeline (LangChain splitter)
    ├── recursive_splitting.py  # the hand-written recursive character splitter
    ├── search.py               # BM25 retrieval
    ├── augmentation.py         # grounding prompt construction
    ├── answer.py               # generation orchestration
    ├── llm_sdk.py              # Qwen3-0.6B wrapper (template / encode / generate / decode)
    ├── evaluation.py           # Recall@k
    ├── test.py                 # bm25s scratch example
    └── models/                 # Pydantic / plain data models
```

---

## Resources

### Retrieval and BM25

- Robertson & Zaragoza, *The Probabilistic Relevance Framework: BM25 and Beyond* (2009) — the original formulation of the scoring function used here.
- [Introduction to Information Retrieval](https://nlp.stanford.edu/IR-book/), Manning, Raghavan & Schütze — chapters 6 and 11 on term weighting and probabilistic retrieval.
- [`bm25s` documentation and paper](https://github.com/xhluca/bm25s) — the sparse-matrix implementation strategy that makes query time a column lookup.
- [Elasticsearch: practical BM25](https://www.elastic.co/blog/practical-bm25-part-2-the-bm25-algorithm-and-variables) — a readable walkthrough of what `k₁` and `b` actually do.

### RAG

- Lewis et al., *Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks* (2020) — the paper that named the pattern.
- [Pinecone: chunking strategies for LLM applications](https://www.pinecone.io/learn/chunking-strategies/) — background for the chunk-size trade-off.
- [LangChain `RecursiveCharacterTextSplitter`](https://python.langchain.com/docs/how_to/recursive_text_splitter/) — read as a specification, then reimplemented in `src/recursive_splitting.py`.

### Tooling and models

- [vLLM documentation](https://docs.vllm.ai/) and [source](https://github.com/vllm-project/vllm) — the corpus itself.
- [Hugging Face Transformers: text generation](https://huggingface.co/docs/transformers/llm_tutorial) and [chat templating](https://huggingface.co/docs/transformers/chat_templating).
- [Qwen3-0.6B model card](https://huggingface.co/Qwen/Qwen3-0.6B) — the generator, including the `enable_thinking=False` chat-template flag.
- [Pydantic](https://docs.pydantic.dev/) — validation of the dataset and result schemas.

### Use of AI

AI assistants (Claude, ChatGPT) were used as a reference and review tool, not as a code
generator for the pipeline itself. Specifically:

- **Concept clarification.** Explaining the BM25 length-normalisation term and why it
  penalises large chunks, and explaining why dense retrieval would be expected to behave
  differently on identifier-heavy queries. This informed the chunk-size ablation and the
  decision to stay sparse.
- **Debugging.** Narrowing down the offset-drift bug described in *Challenges faced* — the
  symptom (0 % recall with visibly correct chunk text) was explained to the assistant, which
  helped identify that indices were relative rather than absolute. The `start_index` fix was
  written and verified by hand.
- **API lookups.** Clarifying `transformers` details: that `generate()` returns the prompt
  concatenated with the completion (hence the `generated[:, prompt_length:]` slice), and the
  meaning of `add_generation_prompt` / `enable_thinking` in `apply_chat_template`.
- **Prompt engineering.** Iterating on the numbered rule list in `src/augmentation.py`.
  Early versions let the 0.6B model answer from pretraining when retrieval failed; the
  explicit rules about reproducing commands verbatim, citing `[Source n]`, and emitting a
  fixed fallback sentence were refined with assistant feedback and then validated against
  the dataset.
- **This README.** Drafted with assistant help for structure and wording. Every number
  reported here was produced by running the commands in this repository — the recall tables,
  the chunk statistics and the timings are measured output, not estimates.

The splitter, indexer, retriever, evaluator and CLI were designed and written by hand; AI was
used the way documentation and a rubber duck are used.
