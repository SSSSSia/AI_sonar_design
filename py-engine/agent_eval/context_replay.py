"""Reproduce the handoff from retrieval to extraction and writing with an identical fixed fixture."""
import os
from types import SimpleNamespace
from unittest.mock import patch

from agents import task_memory
from agents.a2_scheme import agent
from agents.retrieval_context import pack_context
from llm.context_window import fits


def replay(limit, *, baseline):
    # Reconstruct the old uniform packer by disabling only the new loss feedback.
    rows = [dict(doc_id=f"D{i}", location="p1", snippet=("水听器外径为 32 mm。" if i == 0 else "")
                 + "原文记录。" * 342 + ("水听器长度为 73 mm。" if i == 0 else "")) for i in range(8)]
    ir1 = {"retrieved_context": rows, "retrieval_trace": [
        {"query": "水听器外径和长度" if i == 0 else "构型", "evidence_indices": [i]} for i in range(8)]}
    prompts = []
    def response(messages, max_tokens, **kwargs):
        assert fits(messages, max_tokens)
        prompts.append(messages[-1]["content"])
        return "[]" if len(prompts) == 1 else "# 测试方案"

    verify = task_memory.context_losses
    check = (lambda *_: ([], ())) if baseline else verify
    with patch.dict(os.environ, SONAR_CONTEXT_TOKENS=str(limit), SONAR_TOKENIZER_JSON=""), \
            patch.object(task_memory, "context_losses", check):
        result = agent.A2Agent(SimpleNamespace(chat=response)).run(ir1)
    usage = result["context_usage"]
    clipped = sum(len(g["fields"]) for g in verify(ir1, usage)[0])
    alerts = sum(len(g["fields"]) for g in result.get("task_memory", {}).get("context_gaps", []))
    assert all(("受上下文限制" in text) == bool(alerts) for text in prompts)
    assert usage["used_chars"] <= 12000
    assert len(pack_context(ir1).documents) == 8
    return (limit, "均分" if baseline else "复核", usage["used_chars"],
            sum(bool(e["sent_chars"]) for e in usage["entries"]),
            2 - clipped, alerts, len(prompts), int("降级模式" in result["design_document"]))


def main():
    if not __debug__:
        raise RuntimeError("请启用断言")
    print("窗口,方式,取值包字符含标头,来源数,可见字段数,提示字段数,模型替身调用数,文档降级")
    for limit in (4096, 8192, 16384, 32768):
        old = replay(limit, baseline=True)
        new = replay(limit, baseline=False)
        assert old[3] <= new[3] and old[4] <= new[4]
        assert new[4] + new[5] == 2
        if limit == 32768:
            assert old[4] == 1 and new[4] == 2 and new[3] == 8 and not new[-1]
        print(*old, sep=",")
        print(*new, sep=",")


if __name__ == "__main__":
    main()
