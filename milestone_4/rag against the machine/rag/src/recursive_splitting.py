from .models.Chunk import Chunk, Language

def get_priority_seps(lang: Language) -> list[str]:
    if not isinstance(lang, Language):
        raise ValueError("wrong language")
    match lang:
        case Language.PYTHON:
            return [
                "\nclass ",
                "\ndef ",
                "\n\tdef ",
                "\n\n",
                "\n",
                " ",
                ""
            ]
        case Language.TEXT:
            return [
                "\n\n",
                "\n",
                " ",
                "",
            ]
        case _:
            return []

def select_separator(text: str, seps: list[str]) -> str:
    for sep in seps:
        if sep in text:
            return sep
    return ""


def split_text(text: str, separator: str, start_index: int = 0) -> list[Chunk]:
    occurs = []
    if separator == "":
        chunks = list(text)
        for i, c in enumerate(chunks):
            occurs.append(
                Chunk(
                    first_index=i + start_index,
                    last_index=i + start_index + 1,
                    content=c
                )
            )
        return occurs
    start = 0
    next_occur = text.find(separator)
    while next_occur != -1:
        next_start = next_occur + len(separator)
        occurs.append(
            Chunk(
                first_index=start + start_index,
                last_index=next_occur + len(separator) + start_index,
                content=text[start: next_occur + len(separator)]
            )
        )
        if next_start <= len(text) - 1:
            start = next_start
            next_occur = text.find(separator, start)
        else:
            break
    if occurs == []:
        return [
            Chunk(
                first_index=start_index,
                last_index=len(text) + start_index,
                content=text
            )
        ]
    if next_start < len(text):
        occurs.append(
            Chunk(
                first_index=next_start + start_index,
                last_index=len(text) + start_index,
                content=text[next_start:]
            )
        )
    return occurs

def recursive_splitting(text: str, separators: list[str], chunk_size: int, start_index: int = 0) -> list[Chunk]:
    separator = select_separator(text, separators)

    chunks = split_text(text, separator, start_index)
    final_chunks = []
    for chunk in chunks:
        if len(chunk.content) > chunk_size:
            final_chunks.extend(recursive_splitting(chunk.content, separators[separators.index(separator) + 1:], chunk_size, chunk.first_index))
        else:
            final_chunks.append(chunk)
    return final_chunks

def merge_chunks(chunks: list[Chunk], chunk_size: int, overlap: int) -> list[Chunk]:
    if not chunks:
        return []
    final_merged_chunks = []
    i = 0
    next_chunk = chunks[i]
    while i < len(chunks):
        if i + 1 < len(chunks):
            potential_chunk = Chunk(
                first_index=next_chunk.first_index,
                last_index=chunks[i + 1].last_index,
                content=next_chunk.content + chunks[i + 1].content
            )
        else:
            potential_chunk = next_chunk
        if len(potential_chunk.content) > chunk_size:
            final_merged_chunks.append(next_chunk)
            if i + 1 < len(chunks):
                next_size = overlap + len(chunks[i + 1].content)
                if next_size > chunk_size:
                    this_overlap = chunk_size - len(chunks[i + 1].content)
                else:
                    this_overlap = overlap
                if this_overlap:
                    next_chunk = Chunk(
                        first_index=chunks[i + 1].first_index - this_overlap,
                        last_index=chunks[i + 1].last_index,
                        content=next_chunk.content[-this_overlap:] + chunks[i + 1].content
                    )
                else:
                    next_chunk = chunks[i + 1]
                i += 1
            else:
                next_chunk = Chunk(
                    first_index=-1,
                    last_index=-1,
                    content=""
                )
                break
        else:
            next_chunk = potential_chunk
            i += 1
    if next_chunk.content:
        final_merged_chunks.append(next_chunk)
    return final_merged_chunks


def split(language: Language, text: str, chunk_size: int, chunk_overlap: int) -> list[Chunk]:
    separators = get_priority_seps(language)
    chunks = recursive_splitting(text, separators, chunk_size, 0)
    merged_chunks = merge_chunks(chunks, chunk_size, chunk_overlap)
    return merged_chunks
