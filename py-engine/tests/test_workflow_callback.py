"""非幂等工作流回调的离线边界测试。"""

from unittest.mock import Mock

import httpx
import pytest

from storage import log_store
from worker import tasks


@pytest.fixture
def transport(monkeypatch):
    post = Mock()
    sleep = Mock()
    append = Mock()
    monkeypatch.setattr(tasks.httpx, "post", post)
    monkeypatch.setattr(tasks.time, "sleep", sleep)
    monkeypatch.setattr(log_store, "append", append)
    return post, sleep, append


def test_pre_send_failures_can_reconnect(transport):
    post, sleep, append = transport
    post.side_effect = [httpx.ConnectTimeout("test"), httpx.ConnectError("test"),
                        httpx.Response(200, json={"code": 0})]
    assert tasks._fire_session_event("s1", "STAGE_DONE", stage="A3", version=8)
    for request in post.call_args_list:
        assert request.kwargs["json"] == {"event": "STAGE_DONE", "stage": "A3", "version": 8}
    assert post.call_count == 3 and sleep.call_count == 2
    append.assert_not_called()


@pytest.mark.parametrize("result", [
    httpx.Response(503, text="ignored"),
    httpx.Response(200, json={"code": 409, "message": "ignored"}),
    httpx.Response(200, json={"code": False}),
    httpx.Response(200, json={"accepted": True}),
    httpx.Response(204),
    httpx.ReadTimeout("ignored"),
    httpx.WriteError("ignored"),
])
def test_unconfirmed_callback_does_not_repost_or_fire_fail(transport, result):
    post, sleep, append = transport
    post.side_effect = [result, httpx.Response(200, json={"accepted": True})]
    assert not tasks._fire_session_event("s1", "STAGE_DONE", stage="A4", version=9)
    sleep.assert_not_called()
    assert post.call_count == 2  # 一次工作流事件，一次实时错误提示
    assert post.call_args_list[0].kwargs["json"] == {"event": "STAGE_DONE", "stage": "A4", "version": 9}
    assert post.call_args_list[1].kwargs["json"]["type"] == "log"
    sid, level, message = append.call_args.args
    assert sid == "s1" and level == "error"
    assert "未确认" in message and "ignored" not in message
    assert "A4 v9" in message and "恢复进度" in message


@pytest.mark.parametrize("stage,version", [(None, 1), ("A1", None), ("A6", 1), ("A2", 0), ("A2", True)])
def test_missing_or_invalid_snapshot_never_advances_by_guess(transport, stage, version):
    post, _, _ = transport
    assert not tasks._fire_session_event("s1", "STAGE_DONE", stage=stage, version=version)
    post.assert_not_called()


def test_terminal_callback_and_failure_are_version_bound(transport):
    post, _, _ = transport
    post.return_value = httpx.Response(200, json={"code": 0})
    assert tasks._fire_session_event("s", "STAGE_DONE", stage="A5", version=7)
    assert post.call_args.kwargs["json"] == {"event": "STAGE_DONE", "stage": "A5", "version": 7}
    assert tasks._fire_session_event("s", "FAIL", stage="A5", input_id="i4")
    assert post.call_args.kwargs["json"] == {"event": "FAIL", "stage": "A5", "input_id": "i4"}


def test_connection_retries_bounded_and_log_survives_notify_error(transport):
    post, sleep, append = transport
    post.side_effect = httpx.ConnectError("test")
    assert not tasks._fire_session_event("s", "COMPLETE")
    assert sleep.call_count == 2 and post.call_count == 4
    append.assert_called_once()


def test_rejected_notification_is_logged_locally(transport, caplog):
    post, _, _ = transport
    post.return_value = httpx.Response(200, json={"accepted": False})
    tasks._notify_ir_updated("s1", "IR3", 4)
    assert "ir_updated 通知未确认" in caplog.text
