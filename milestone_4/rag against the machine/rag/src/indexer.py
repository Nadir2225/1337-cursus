from pathlib import Path
import bm25s

from .InvertedIndex import InvertedIndex
from .recursive_splitting import split
from .models.MinimalSource import MinimalSource
from .models.Chunk import Chunk, Language
from tqdm import tqdm

BAR_FORMAT = (
    "{desc:<12}{percentage:3.0f}%|{bar:10}| {n_fmt}/{total_fmt}"
    " [{elapsed}<{remaining}, {rate_int} {unit}/s]"
)

class Progress(tqdm):

    @property
    def format_dict(self):
        d = super().format_dict
        rate = d["rate"] or (d["n"] / d["elapsed"] if d["elapsed"] else 0)
        d["rate_int"] = f"{rate:.0f}"
        return d


    def progress(iterable, desc: str, unit: str, total: int | None = None):
        return Progress(
            iterable,
            desc=desc,
            unit=unit,
            total=total,
            ascii=True,
            bar_format=BAR_FORMAT
        )

def chunker(file_path: Path, max_size: int) -> tuple[list[str], list[MinimalSource]]:
    lang = None
    if file_path.suffix == ".py":
        lang = Language.PYTHON
    elif file_path.suffix == ".md":
        lang = Language.TEXT
    elif file_path.suffix == ".txt":
        lang = Language.TEXT
    else:
        raise Exception("chunking error: wrong file extension")
    if max_size <= 0:
        raise ValueError("[ERROR] max_size is less or equal to 0")

    with open(file_path, "r") as f:
        text = f.read()
        if not text:
            return [], []
        docs: list[Chunk] = split(
            language=lang,
            text=text,
            chunk_size=max_size,
            chunk_overlap=min(100, max_size // 5),
        )
        chunks = []
        texts = []
        for doc in docs:
            chunks.append(
                MinimalSource(
                    file_path=str(file_path),
                    first_character_index=doc.first_index,
                    last_character_index=doc.last_index
                )
            )
            texts.append(doc.content)
        
        return texts, chunks


def eligible_file(path: Path):
    valid_ext = path.suffix in (".py", ".md", ".txt")
    return path.is_file() and valid_ext


# def indexer(max_size: int):
#     raw_path = Path("data/raw/vllm-0.10.1")
#     processed_path = Path("data/processed")

#     files = [path for path in raw_path.rglob("*") if eligible_file(path)]
#     chunks: list[MinimalSource] = []
#     texts: list[str] = []
#     for file in Progress.progress(files, "Chunking: ", "file"):
#         new_text, new_chunks = chunker(file, max_size)
#         chunks += new_chunks
#         texts += new_text

#     corpus_tokens = bm25s.tokenize(
#         Progress.progress(texts, "Tokenizing: ", "chunk"),
#         stopwords=None,
#         show_progress=False
#     )

#     # print(corpus_tokens.ids)
#     # print(corpus_tokens.vocab)

#     retriver = bm25s.BM25()

#     retriver.index(corpus_tokens, show_progress=False)

#     retriver.save(
#         processed_path,
#         corpus=[chunk.model_dump() for chunk in chunks]
#     )

#     print(f"Ingestion complete! Indices saved under {processed_path}/")

def indexer(max_size: int):
    inverted_index = InvertedIndex()
    raw_path = Path("data/raw/vllm-0.10.1")
    processed_path = Path("data/processed")

    files = [path for path in raw_path.rglob("*") if eligible_file(path)]

    chunks: list[MinimalSource] = []
    texts: list[str] = []
    for file in Progress.progress(files, "Chunking: ", "file"):
        new_text, new_chunks = chunker(file, max_size)
        chunks += new_chunks
        texts += new_text
    i = 0
    for chunk in Progress.progress(chunks, "Tokenizing: ", "chunk"):
        inverted_index.add_document(chunk, texts[i])
        i += 1

    inverted_index.save(processed_path)

    print(f"Ingestion complete! Indices saved under {processed_path}/")