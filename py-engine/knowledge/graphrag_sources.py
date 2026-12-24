"""Only exact, independently located GraphRAG sources can be used as evidence."""
from __future__ import annotations

import logging
from collections import Counter
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger("sonarcad.knowledge")
_FILES = ("documents.parquet", "text_units.parquet")


def source_stamp(kb_dir: Path) -> tuple:
    """Invalidate source lookups and unscoped retrieval cache after reindexing."""
    output = Path(kb_dir).resolve() / "output"
    try:
        stats = [(output / f).stat() for f in _FILES]
    except OSError:
        return output, ()
    return output, tuple((s.st_mtime_ns, s.st_size) for s in stats)


@lru_cache(maxsize=2)
def _index(output: Path, stamp: tuple) -> dict[str, tuple[str, str]]:
    # Optional dependency, like the SDK. GraphRAG 3.2 derives short_id from
    # the original frame index (read_text_units), not the entity number.
    import pandas as pd

    docs = pd.read_parquet(output / _FILES[0], columns=["id", "title"])
    units = pd.read_parquet(output / _FILES[1], columns=["id", "document_id", "text"])
    if source_stamp(output.parent)[1] != stamp:
        raise ValueError("index changed while loading")
    # Fail closed for duplicate titles, duplicate IDs and ambiguous source labels.
    docs = docs[~docs.id.duplicated(keep=False) & ~docs.title.duplicated(keep=False)]
    titles = {i: title for i, title in docs.itertuples(index=False, name=None)
              if isinstance(i, str) and i and isinstance(title, str) and title.strip() == title
              and title not in ("", "?", "knowledge-base", "kb-graph")
              and not any(c in title for c in "#[]\r\n")}
    counts = Counter(map(str, units.index))
    units = units[~units.id.duplicated(keep=False)]
    return {str(key): (titles[doc], text)
            for key, uid, doc, text in units.itertuples(name=None)
            if counts[str(key)] == 1 and str(key).isascii() and str(key).isdecimal()
            and isinstance(uid, str) and uid and doc in titles and isinstance(text, str) and text.strip()}


def source_hits(kb_dir: Path, context: dict) -> list[dict[str, str]]:
    """Keep ranked Sources only. Never promote a generated answer or entity text.

    Preserve the complete text for the exact-match check, even if the caller
    later clips the A1 snapshot at 2,000 characters.
    """
    sources = context.get("sources") if isinstance(context, dict) else None
    if sources is None:
        return []
    try:
        if hasattr(sources, "to_dict"):
            if not sources.columns.is_unique:
                return []
            sources = sources.to_dict("records")
        if not isinstance(sources, list) or not sources:
            return []
        output, stamp = source_stamp(kb_dir)
        if not stamp:
            return []
        units = _index(output, stamp)
        result = []
        seen = set()
        for row in sources:
            if not isinstance(row, dict) or row.get("in_context", True) is not True:
                continue
            short = str(row.get("id"))
            if short in seen or short not in units:
                continue
            name, text = units[short]
            if not isinstance(row.get("text"), str) or text != row["text"]:
                continue
            seen.add(short)
            result.append({"doc_id": name, "location": f"text-unit-{short}", "text": text})
        return result
    except Exception as exc:
        logger.warning("GraphRAG 来源索引不可用，仅保留摘要 (%s)", type(exc).__name__)
        return []
