"""The manual live acceptance caller must not auto-confirm model-bound text."""

import importlib.util
import io
from pathlib import Path

import pytest


def live_script():
    script = Path(__file__).resolve().parents[2] / "tools/dev/ai_live_acceptance.py"
    spec = importlib.util.spec_from_file_location("nsched_ai_live_preview_test", script)
    assert spec is not None and spec.loader is not None
    live = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live)
    return live


def test_manual_live_caller_stops_when_the_operator_declines_preview(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = live_script()
    seen = []

    def http(method, url, _token, body=None, key=False):
        seen.append((method, url, body))
        if method == "GET":
            return 200, {"busy": False, "messages": []}
        if url.endswith("/message-previews"):
            return 201, {"id": "preview-id", "model_text": "S001 排班指令", "expires_at": "later"}
        raise AssertionError("operator has not confirmed any model message")

    monkeypatch.setattr(live, "http", http)
    monkeypatch.setattr("builtins.input", lambda _prompt: "取消")
    run = live.Run("http://synthetic.invalid", "ward", "synthetic-token")
    with pytest.raises(RuntimeError, match="已取消"):
        run.say("session", "合成护士1 排班指令")
    assert "S001 排班指令" in capsys.readouterr().out
    assert sum(method == "POST" for method, _url, _body in seen) == 1


def test_manual_live_caller_sends_only_the_preview_id_after_operator_confirmation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = live_script()
    posts = []
    sent = False

    def http(method, url, _token, body=None, key=False):
        nonlocal sent
        if method == "GET":
            return 200, {
                "busy": False,
                "messages": [{"role": "assistant", "text": "合成回复"}] if sent else [],
            }
        posts.append((url, body))
        if url.endswith("/message-previews"):
            assert body == {"text": "合成护士1 排班指令", "private_note": "合成本地私密备注"}
            return 201, {"id": "preview-id", "model_text": "S001 排班指令", "expires_at": "later"}
        assert url.endswith("/messages") and body == {"preview_id": "preview-id"}
        sent = True
        return 202, {"accepted": True}

    monkeypatch.setattr(live, "http", http)
    monkeypatch.setattr("builtins.input", lambda _prompt: "SEND")
    result = live.Run("http://synthetic.invalid", "ward", "synthetic-token").say(
        "session", "合成护士1 排班指令", "合成本地私密备注"
    )
    assert result["messages"] == [{"role": "assistant", "text": "合成回复"}]
    assert len(posts) == 2
    output = capsys.readouterr().out
    assert "S001 排班指令" in output and "合成本地私密备注" not in output


def test_noninteractive_live_run_stops_before_credentials_or_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = live_script()
    monkeypatch.setattr(live.sys, "stdin", io.StringIO(""))

    def credentials_must_not_be_read(_key: str) -> None:
        pytest.fail("noninteractive run must stop before reading credentials")

    monkeypatch.setattr(live, "env_value", credentials_must_not_be_read)
    with pytest.raises(SystemExit, match="交互终端"):
        live.main()
