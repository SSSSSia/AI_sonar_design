"""A1 只留快照。A2 两阶段共用一次分配的、可按快照下标回切的检索包。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import chain, zip_longest

SNAPSHOT_CHARS = 2_000
BUDGET_CHARS = 12_000
_SEPARATOR = "\n\n---\n\n"
_LABEL = {"document": "原文", "graph": "图谱线索（不可取值）", "summary": "摘要（不可取值）"}
# 不把换行、小数点或单位中的点当作可靠句界。
_STOP = re.compile(r"[。！？!?；;]|\.(?=\s)")


@dataclass(frozen=True)
class ContextPack:
    text: str
    documents: list[dict]  # 仅包内可定位原文，片段与提示逐字一致
    usage: dict


def snapshot(text: str) -> dict:
    row: dict = {"snippet": text[:SNAPSHOT_CHARS]}
    if len(text) >= SNAPSHOT_CHARS:
        row["snippet_truncated"] = len(text) > SNAPSHOT_CHARS
    return row


def _kind(row: dict) -> str:
    if row.get("kind") == "graph" or row.get("doc_id") == "kb-graph":
        return "graph"
    if (row.get("kind", "doc") != "doc" or row.get("doc_id") in (None, "", "?", "knowledge-base")
            or row.get("location") in (None, "", "?", "unknown")):
        return "summary"
    return "document"


def _rounds(indices: list[int], trace: list[dict]):
    """每轮每个子查询取一条，复用同一片段的多个查询只付一次预算。旧快照同轮均分。"""
    remaining = dict.fromkeys(indices)
    groups = [[i for i in step["evidence_indices"] if i in remaining] for step in trace]
    for group in zip_longest(*groups):
        batch = [i for i in dict.fromkeys(group) if i in remaining]
        for i in batch:
            del remaining[i]
        if batch:
            yield batch
    if remaining:
        yield list(remaining)


def _prefix(text: str, limit: int, clipped: bool) -> str:
    """仅可发送和验证完整前缀。不能把截断处的“20 mm 至 30 mm”变成单值。"""
    if limit <= 0:
        return ""
    if not clipped and len(text) <= limit:
        return text
    end = 0
    for boundary in _STOP.finditer(text, 0, limit):
        end = boundary.end()
    return text[:end]


def pack_context(ir1: dict, budget_chars: int = BUDGET_CHARS, *,
                 reserve_documents: tuple[int, ...] = ()) -> ContextPack:
    """按原文、图谱、摘要优先级装包，出处和正文同时入选或一起省略。"""
    rows = ir1.get("retrieved_context", [])
    entries = []
    headers = []
    for i, row in enumerate(rows):
        kind = _kind(row)
        size = len(row["snippet"])
        # 旧版恰好触顶时无法分辨是否被截断，保守地舍弃最后一个不完整句子。
        clipped = row.get("snippet_truncated", size == SNAPSHOT_CHARS)
        entries.append(dict(index=i, kind=kind, source_chars=size, sent_chars=0,
                            truncated_at_source=clipped))
        headers.append(f"{_LABEL[kind]} [{row.get('doc_id', '?')}#{row.get('location', '?')}]\n")

    pieces, documents = [], []
    # 每个入选片段统一计一个分隔符，首条的开销在此抵消。
    remaining = budget_chars + len(_SEPARATOR)
    for kind in _LABEL:
        indices = [e["index"] for e in entries if e["kind"] == kind]
        preferred = [i for i in dict.fromkeys(reserve_documents) if i in indices and kind == "document"]
        rest = [i for i in indices if i not in preferred]
        batches = _rounds(rest, ir1.get("retrieval_trace", []))
        if preferred:
            batches = chain([preferred], batches)
        for batch in batches:
            # 短片段先分配，余量由本轮其他子查询共享；输出仍按原检索顺序。
            lengths = sorted(batch, key=lambda i: len(headers[i]) + entries[i]["source_chars"])
            for n, i in enumerate(lengths):
                slots = len(batch) - n
                share = remaining // slots - len(_SEPARATOR)
                limit = min(SNAPSHOT_CHARS, share - len(headers[i]))
                text = _prefix(rows[i]["snippet"], limit, entries[i]["truncated_at_source"])
                if text:
                    entries[i]["sent_chars"] = len(text)
                    remaining -= len(_SEPARATOR) + len(headers[i]) + len(text)
            for i in batch:
                size = entries[i]["sent_chars"]
                if size:
                    text = rows[i]["snippet"][:size]
                    pieces.append(headers[i] + text)
                    if kind == "document":
                        # 核验器只能拿到模型在参数提取阶段见到的正文，排除纯文档摘录。
                        doc = {k: v for k, v in rows[i].items() if k != "tail_notes"}
                        doc["snippet"] = text
                        if size < entries[i]["source_chars"] or entries[i]["truncated_at_source"]:
                            doc["snippet_truncated"] = True
                        documents.append(doc)
    text = _SEPARATOR.join(pieces)
    return ContextPack(text, documents, dict(budget_chars=budget_chars, used_chars=len(text), entries=entries))
