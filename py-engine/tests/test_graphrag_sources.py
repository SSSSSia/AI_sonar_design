"""GraphRAG 来源适配回归。只用临时 parquet 和离线 SDK 回件。"""
from __future__ import annotations

import pytest

from agents.a1_requirement.agent import _evidence_rows
from agents.retrieval_context import pack_context
from knowledge import service
from knowledge.graphrag_sources import source_hits

pd = pytest.importorskip("pandas")
pytest.importorskip("pyarrow")

TEXT = "水听器的长度为 80 mm。"
LONG = "适用条件。" + "甲" * 1995 + "尾部条件。"


@pytest.fixture
def kb(tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    pd.DataFrame({"id": ["d", "x", "y", "z"],
                  "title": ["手册.txt", "重复", "重复", "含#分隔符"]}).to_parquet(output / "documents.parquet")
    pd.DataFrame({
        "id": ["u", "v", "w", "s", "t", "p", "p"],
        "document_id": ["d", "d", "x", "z", "missing", "d", "d"],
        "text": [TEXT, LONG, TEXT, TEXT, TEXT, TEXT, TEXT],
        "human_readable_id": [42, 0, 5, 6, 7, 8, 9],
    }).to_parquet(output / "text_units.parquet")
    return tmp_path


def test_sdk_uses_frame_index_and_exact_content_in_retrieval_order(kb):
    rows = [{"id": "1", "text": LONG}, {"id": 0, "text": TEXT}, {"id": "1", "text": LONG}]
    expected = [{"doc_id": "手册.txt", "location": "text-unit-1", "text": LONG},
                {"doc_id": "手册.txt", "location": "text-unit-0", "text": TEXT}]
    for sources in [pd.DataFrame(rows), rows]:
        assert source_hits(kb, {"sources": sources}) == expected


def test_reject_ambiguous_wrong_source_and_changed_tail(kb):
    rows = [{"id": x, "text": TEXT} for x in [2, 3, 4, 5, 6, 42, "unknown"]]
    rows += [{"id": 1, "text": LONG[:2000] + "伪造结尾。"}, {"id": 0, "text": TEXT, "in_context": False},
             {"id": 0, "text": TEXT.strip("。")}, {"id": 0, "text": TEXT + " "}]
    assert not source_hits(kb, {"sources": rows, "entities": [{"id": 0, "text": TEXT}]})
    assert not source_hits(kb, {"reports": [{"id": 0, "text": TEXT}]})


def test_duplicate_frame_index_rejected(kb):
    path = kb / "output" / "text_units.parquet"
    df = pd.read_parquet(path).iloc[:2]
    df.index = [1, 1]
    df.to_parquet(path)
    assert not source_hits(kb, {"sources": [{"id": 1, "text": LONG}]})


def test_local_and_basic_keep_original_text_for_a1_and_a2(kb, monkeypatch):
    class SDK:
        def query_local_sync(self, q):
            return {"success": False} if q == "basic" else self.query_basic_sync(q)

        def query_basic_sync(self, q):
            return {"success": True, "response": "摘要中的数值 77 mm",
                    "context": {"sources": [{"id": "0", "text": TEXT}, {"id": "1", "text": LONG}]}}

        def query_batch_sync_with_fallback(self, queries):
            return [dict(self.query_basic_sync(q), level=q) for q in queries]

    monkeypatch.setattr(service, "_load_sdk", lambda path: SDK())
    svc = service.GraphRAGService(kb)
    levels = ["local", "basic"]
    for level, result in zip(levels, svc.query_batch(levels), strict=True):
        assert result == svc._query_uncached(level)
        assert result.level == level and result.degraded_from == (["local"] if level == "basic" else [])
        assert result.refs == [{"doc_id": "手册.txt", "location": f"text-unit-{i}"} for i in range(2)]
        rows = _evidence_rows(result)
        assert rows[1]["snippet_truncated"] and rows[1]["snippet"] == LONG[:2000]
        packed = pack_context({"retrieved_context": rows})
        assert packed.documents[0]["snippet"] == TEXT
        assert "77 mm" not in packed.text and "尾部" not in packed.text


def test_missing_or_changed_index_fails_closed(kb, monkeypatch):
    monkeypatch.setattr(service, "_load_sdk", lambda path: None)
    svc = service.GraphRAGService(kb)
    result = {"response": "摘要", "context": {"sources": [{"id": 0, "text": TEXT}]}}
    assert svc._sdk_result(result, "local").hits
    (kb / "output" / "documents.parquet").write_bytes(b"bad index")
    out = svc._sdk_result(result, "local")
    assert not out.hits and not out.refs
    assert not pack_context({"retrieved_context": _evidence_rows(out)}).documents


def test_scoped_empty_never_uses_global_index(kb, monkeypatch):
    monkeypatch.setattr(service, "_load_sdk", lambda path: object())
    svc = service.GraphRAGService(kb)
    monkeypatch.setattr(svc, "_scope_doc_ids", lambda scope: [])
    assert svc._query_uncached("水听器", kb_ids=["kb"]).level == "unavailable"
