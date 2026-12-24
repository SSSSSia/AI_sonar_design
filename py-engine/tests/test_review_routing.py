"""审阅路由评测的离线验收。所有出站调用均由测试替身接管。"""
import json

import pytest

from services import review_routing as probe


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(probe.httpx, "post", lambda *a, **kw: pytest.fail("禁止联网"))
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)


def test_default_with_key_still_runs_rules_only(monkeypatch, capsys):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-only")
    probe.main([])
    result, = json.loads(capsys.readouterr().out)["results"]
    assert result["method"] == "rules"
    assert result["n"] == 12
    assert result["wrong_auto"] == result["errors"] == 0
    assert {r["route"] for r in result["rows"]} == set(probe.CRITERIA)
    assert result["median_ms"] >= 0


@pytest.mark.parametrize("args", [["--live"], ["--li"], ["--live", "不能发送自定义文本"]])
def test_no_implicit_live_or_free_text(args, monkeypatch):
    if args != ["--live"]:
        monkeypatch.setenv("TYPESAFE_API_KEY", "test-only")
    with pytest.raises(SystemExit) as exc:
        probe.main(args)
    assert exc.value.code == 2


def _run_live(monkeypatch, answer):
    requests = []
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-only")

    def post(url, **options):
        body = options["json"]
        assert url == probe.ENDPOINT
        assert options["headers"] == {"Authorization": "Bearer test-only"}
        assert not options["follow_redirects"] and not options["trust_env"]
        assert set(body) == {"state", "model", "questions"}
        assert body["model"] == "jev-latest"
        assert body["state"] == probe.CASES[len(requests)][0]
        assert body["questions"]["route"]["criteria"] == probe.CRITERIA
        requests.append(body)
        return probe.httpx.Response(200, request=probe.httpx.Request("POST", url),
                                    json={"answers": {"route": answer(len(requests))}})

    monkeypatch.setattr(probe.httpx, "post", post)
    probe.main(["--live"])
    assert len(requests) == len(probe.CASES)


def test_mock_live_separates_manual_review_from_abstention(monkeypatch, capsys):
    def answer(i):
        return {"type": "choice", "choice": "a3" if i == 10 else probe.CASES[i-1][1],
                "confidence": 0.7 if i == 1 else 0.8}

    _run_live(monkeypatch, answer)
    out = capsys.readouterr().out
    assert "test-only" not in out
    _, live = json.loads(out)["results"]
    assert (live["hits"], live["abstentions"], live["errors"], live["wrong_auto"]) == (10, 1, 0, 1)
    assert live["rows"][-1]["route"] == "review"


def test_malformed_answers_never_auto_route(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        _run_live(monkeypatch, lambda _: {"type": "choice", "choice": "a3", "confidence": True})
    assert exc.value.code == 1
    _, live = json.loads(capsys.readouterr().out)["results"]
    assert live["errors"] == live["n"] and live["wrong_auto"] == live["hits"] == 0
