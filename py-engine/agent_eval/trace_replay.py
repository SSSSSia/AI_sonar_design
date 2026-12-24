"""A standalone local-only verification of trace coverage on fixed memory cases."""
from collections import Counter
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    if not __debug__:
        raise RuntimeError("请使用启用断言的 Python 运行")
    sdk = version("opentelemetry-sdk")
    with TemporaryDirectory(prefix="sonarcad-trace-") as location:
        env = dict(os.environ, SONAR_LOCAL_TRACE="1", SONAR_LOCAL_TRACE_DIR=location)
        subprocess.run([sys.executable, "-B", "-m", "agent_eval.memory_replay"], env=env, check=True)
        raw = "".join(f.read_text(encoding="utf8") for f in Path(location).glob("spans-*.jsonl"))
        events = [json.loads(line) for line in raw.splitlines()]
    ids = {e["span"]: e for e in events}
    assert events and len(ids) == len(events) and len({e["trace"] for e in events}) == 1
    root, = [e for e in events if not e["parent"]]
    assert root["name"] == "evaluation.project_memory"
    for event in events:
        assert set(event) == {"span", "trace", "parent", "name", "duration_ms", "start_ns", "failed", "counts"}
        assert not event["failed"] and event["duration_ms"] >= 0
        assert all(type(v) in {int, bool} for v in event["counts"].values())
        depth, node = 0, event
        while node["parent"]:
            node = ids[node["parent"]]
            depth += 1
            assert depth < len(ids)
        assert node == root
        if event["name"] == "kb.lookup":
            assert ids[event["parent"]]["name"] == "a1.retrieve"
    assert all(text not in raw for text in ("25 mm", "水听器", "30 kHz", "memory_refs", "source_session_id"))
    counts = Counter(e["name"] for e in events)
    assert counts["a1.retrieve"] == counts["memory.compare"] == counts["a2.scheme"] == 5
    assert counts["kb.lookup"] == sum(e["counts"].get("queries",0) + e["counts"].get("followups",0)
                                       for e in events)
    print(f"OpenTelemetry {sdk} | {len(events)} spans | {counts['kb.lookup']} lookups | trace verified")


if __name__ == "__main__":
    main()
