"""Tests use synthetic modifications of a temporary sanitized snapshot only."""
import csv
import io
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_history as history


@pytest.fixture
def source(tmp_path):
    if not history.BASE.is_file():
        pytest.skip("本地面试资料未随仓库发布")
    ref = json.loads(history.BASE.read_bytes())
    old = [(name, history.BASE, side) for name, side in zip(history.OLD, ("before", "after"))]
    for key in ("prompts", "controlled", "repairs"):
        ref.pop(key)
    for part in ("scores", "outputs"):
        ref[part].pop("before")
        for case in history.CAD:
            del ref[part]["after"][case]
    for case in history.CAD:
        del ref["spec"][case]
    return old, ref, tmp_path / "result.json"


def render(source):
    old, ref, file = source
    file.write_text(json.dumps(ref, ensure_ascii=False), encoding="utf8")
    return history.render([*old, ("新一轮", file, "after")])


def test_subset_keeps_all_denominators_and_reports_untested(source):
    report = render(source)
    assert report["csv"].startswith(b"\xef\xbb\xbf")
    rows = csv.reader(io.StringIO(report["csv"].decode("utf-8-sig")))
    assert next(rows) == ["评测分组", "指标", *history.OLD, "新一轮"]
    values = {(section, key): cols for section, key, *cols in rows}
    summary = "真实模型业务效果"
    assert values[summary, "用户明示参数严格命中"] == ["14/27（51.85%）", "25/27（92.59%）", "25/27（92.59%）"]
    assert values[summary, "合计 token"] == ["58,836", "47,342", "47,342"]
    assert values["独立 CAD 生成与测量", "STEP 重读有效"] == ["1/3（33.33%）"] * 2 + ["未测"]
    assert values["受控行为回放", "满足判据的任务"][-1] == "未测"
    assert values["拖曳线列阵 · array", "可见标记数 / 文档标记数"] == ["0 / 0", "5 / 5", "5 / 5"]
    assert "| 所有明示参数命中的任务 | 4/5（80.00%） | 3/5（60.00%） | 3/5（60.00%） |" in report["md"].decode()


@pytest.mark.parametrize("change", [
    lambda ref: ref["spec"]["grid"]["rules"].pop(),
    lambda ref: ref["scores"]["after"]["array"].update(fields=3),
    lambda ref: ref["run"]["options"].update(seed=42),
    lambda ref: ref["briefs"].update(dual="其他题"),
    lambda ref: ref["outputs"]["after"].pop("grid"),
])
def test_no_mixed_protocols(source, change):
    change(source[1])
    with pytest.raises(ValueError):
        render(source)


def test_snapshot_never_replaced_and_untrusted_titles_are_escaped(source, tmp_path):
    source[1]["outputs"]["after"]["array"]["title"] = "=1+1|[text](url)\n<test>"
    tables = render(source)
    assert "'=1+1" in tables["csv"].decode("utf-8-sig")
    assert r"=1+1\|\[text\](url) &lt;test&gt;" in tables["md"].decode()
    paths = history.publish(tmp_path, "复核", tables)
    assert history.publish(tmp_path, "复核", tables) == paths
    with pytest.raises(FileExistsError):
        history.publish(tmp_path, "复核", {**tables, "csv":b"other"})
    assert [p.read_bytes() for p in paths] == list(tables.values())


def test_run_directory_is_scoped():
    with pytest.raises(ValueError):
        history.run_path("agent-paired-demo/../other")


def test_frozen_inputs_distinguish_new_calls_and_reused_planning(source):
    _, ref, _ = source
    rows = ref["outputs"]["after"]
    ref["run"].update(mode="A1 frozen, A2 live",
                      fixed={k:r["raw_sha256"] for k,r in rows.items()})
    md = render(source)["md"].decode()
    assert "复用首轮 A1，实测 A2" in md
    assert "| 实际 A2 调用次数 | 10 | 10 | 10 |" in md
    ref["run"]["fixed"]["array"] = "bad"
    with pytest.raises(ValueError, match="冻结"):
        render(source)


def test_retains_failed_run_and_exit_status(source, monkeypatch, tmp_path):
    import eval_agent
    _, ref, _ = source
    folder = tmp_path / "output" / "agent-paired-check"
    folder.mkdir(parents=True)
    reviews = tmp_path / "reviews"
    reviews.mkdir()
    monkeypatch.setattr(history, "ROOT", tmp_path)
    monkeypatch.setattr(history, "REVIEWS", reviews)
    path = folder / "result.json"
    path.write_text(json.dumps(ref), encoding="utf8")
    def fail():
        raise SystemExit("regression")
    with pytest.raises(SystemExit, match="regression"):
        eval_agent.with_history(fail, folder)
    assert (reviews / "agent-paired-check.json").read_bytes() == path.read_bytes()
    assert (reviews / "Agent业务效果对比_check.csv").exists()
    assert (reviews / "Agent业务效果对比_check.md").exists()
    history.archive_run(folder)
    path.write_text(json.dumps(ref, indent=2), encoding="utf8")
    with pytest.raises(FileExistsError):
        history.archive_run(folder)


def test_save_once_in_specified_run(tmp_path, monkeypatch):
    from agent_eval import report
    from types import SimpleNamespace
    directory = tmp_path / "chosen"
    directory.mkdir()
    monkeypatch.setitem(sys.modules, "agent_eval.live", SimpleNamespace(OUT=directory))
    import agent_eval
    monkeypatch.setattr(agent_eval, "live", sys.modules["agent_eval.live"], raising=False)
    monkeypatch.setattr(report, "build", lambda: {"scores": []})
    monkeypatch.setattr(report, "ARCHIVE", tmp_path / "missing")
    monkeypatch.setattr(report, "show", lambda data: None)
    report.main("score")
    report.main("score")
    path = directory / "result.json"
    with pytest.raises(FileExistsError):
        report.save_once(path, {"scores": [1]})
    assert report.read(path) == {"scores": []}


def test_portable_recalculation_without_raw_cases(source, monkeypatch, tmp_path):
    old, ref, _ = source
    monkeypatch.setattr(history, "ROOT", tmp_path)
    monkeypatch.setattr(history, "REVIEWS", tmp_path)
    directory = tmp_path / "output" / "agent-paired-version"
    directory.mkdir(parents=True)
    file = directory / "result.json"
    file.write_text(json.dumps(ref), encoding="utf8")
    paths = history.archive_run(directory)
    file.rename(directory / "retired.txt")
    tables = history.render(old + [("version", history.history_source(directory.name), "after")])
    assert [path.read_bytes() for path in paths] == list(tables.values())
    file.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="不符"):
        history.history_source(directory.name)
