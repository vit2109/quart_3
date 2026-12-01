"""Extend retrieved excerpts with nearby indexed paragraphs in the same section."""

from collections import defaultdict

from infrastructure.knowledge import chunk_store
from infrastructure.knowledge.document_parser import CHUNK_OVERLAP


def _overlap(left: str, right: str) -> int:
    for size in range(min(CHUNK_OVERLAP, len(left), len(right)), 19, -1):
        if left[-size:] == right[:size]:
            return size
    return 0


def _scope(meta: dict) -> tuple:
    return tuple(meta.get(key) for key in ("section_index", "page_number", "section_title", "indexed_at"))


def nearby_sections(hits: list[dict], collection: str) -> dict[str, dict]:
    candidates = [
        hit for hit in hits
        if (meta := hit.get("metadata") or {}).get("document_id")
        and type(meta.get("chunk_index")) is int
        and meta.get("source_type") not in {"tabular", "dataset"}
    ]
    if not candidates:
        return {}
    docs = {hit["metadata"]["document_id"] for hit in candidates}
    indexes = defaultdict(dict)
    for record in chunk_store.all_chunks(collection):
        index = (record.get("metadata") or {}).get("chunk_index")
        if record.get("document_id") in docs and type(index) is int:
            indexes[record["document_id"]][index] = record

    contexts = {}
    covered = set()
    for hit in candidates:
        meta = hit["metadata"]
        doc, index = meta["document_id"], meta["chunk_index"]
        records = indexes[doc]
        focal = records.get(index) or {}
        if (doc, index) in covered or focal.get("id") != hit["id"] or focal.get("text") != hit.get("text"):
            continue
        context = {}
        for key, direction in (("before", -1), ("after", 1)):
            text = hit.get("text") or ""
            parts = []
            for step in (1, 2):
                position = index + direction * step
                neighbor = records.get(position) or {}
                if not neighbor or _scope(neighbor.get("metadata") or {}) != _scope(meta):
                    break
                adjacent = neighbor.get("text") or ""
                if direction < 0:
                    overlap = _overlap(adjacent, text)
                    parts.insert(0, adjacent[:-overlap] if overlap else adjacent)
                else:
                    parts.append(adjacent[_overlap(text, adjacent):])
                covered.add((doc, position))
                text = adjacent
            joined = "\n\n".join(part for part in parts if part)
            if joined:
                context[key] = joined[-650:] if direction < 0 else joined[:650]
        if context:
            covered.add((doc, index))
            contexts[hit["id"]] = context
        if len(contexts) == 3:
            break
    return contexts
