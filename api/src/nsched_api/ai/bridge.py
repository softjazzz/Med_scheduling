"""Client for the nsched-bridge DSH plugin (S05-Q2, plan §7).

``HttpBridge`` talks to the plugin's loopback control port with the shared
service token. ``FakeBridge`` stands in for tests and browser checks (S05-Q13):
it keeps conversations in memory and answers from a small script, calling the
real tool gateway so that proposals are created exactly as with a model.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

ENVELOPE = "nsched-event/v1"
# The bridge is on this machine (or in WSL): never go through a system proxy.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BridgeError(Exception):
    """The bridge could not be reached or refused the request."""


@dataclass
class Message:
    role: str  # "user" | "assistant"
    text: str


@dataclass
class Conversation:
    busy: bool
    messages: list[Message]


class BridgeClient(Protocol):
    def create(self) -> str: ...

    def prompt(self, session_id: str, request_id: str, text: str, context: str) -> None:
        """Queue a user turn; DSH ignores a request id it has seen (AC-19)."""
        ...

    def conversation(self, session_id: str) -> Conversation: ...


class HttpBridge:
    def __init__(self, url: str, token: str, timeout_s: float = 10.0) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        req = urllib.request.Request(
            self.url + path,
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with _DIRECT.open(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as err:
            raise BridgeError(f"bridge {method} {path}: HTTP {err.code}") from err
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise BridgeError(f"bridge {method} {path}: {err}") from err

    def create(self) -> str:
        return str(self._call("POST", "/sessions", {})["sessionId"])

    def prompt(self, session_id: str, request_id: str, text: str, context: str) -> None:
        self._call(
            "POST",
            f"/sessions/{session_id}/prompt",
            {"requestId": request_id, "text": text, "context": context},
        )

    def conversation(self, session_id: str) -> Conversation:
        value = self._call("GET", f"/sessions/{session_id}/messages")
        return Conversation(
            busy=bool(value["busy"]),
            messages=[Message(m["role"], m["text"]) for m in value["messages"]],
        )


# A tool gateway: (dsh session id, tool name, call id, input) -> nsched-tool-result/v1.
ToolRunner = Callable[[str, str, str, dict[str, Any]], dict[str, Any]]

_NO_NIGHTS = re.compile(r"(S\d{3,})[^。！？\n]*?不上夜班")
_STATUS = re.compile(r'status="([a-z_]+)"')


@dataclass
class FakeBridge:
    """Scripted stand-in. "S005 不上夜班" proposes a rule; envelopes are acknowledged;
    anything else is echoed. Everything the model would receive is kept for checks."""

    runner: ToolRunner | None = None
    sessions: dict[str, Conversation] = field(default_factory=dict)
    contexts: dict[str, list[str]] = field(default_factory=dict)
    seen: set[tuple[str, str]] = field(default_factory=set)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def create(self) -> str:
        sid = f"fake-{uuid.uuid4().hex[:12]}"
        with self.lock:
            self.sessions[sid] = Conversation(False, [])
            self.contexts[sid] = []
        return sid

    def prompt(self, session_id: str, request_id: str, text: str, context: str) -> None:
        with self.lock:
            if session_id not in self.sessions:
                raise BridgeError(f"unknown session {session_id}")
            if (session_id, request_id) in self.seen:
                return
            self.seen.add((session_id, request_id))
            self.sessions[session_id].messages.append(Message("user", text))
            self.contexts[session_id].append(context)
        reply = self._reply(session_id, request_id, text)
        with self.lock:
            self.sessions[session_id].messages.append(Message("assistant", reply))

    def conversation(self, session_id: str) -> Conversation:
        with self.lock:
            if session_id not in self.sessions:
                raise BridgeError(f"unknown session {session_id}")
            c = self.sessions[session_id]
            return Conversation(c.busy, list(c.messages))

    def _reply(self, session_id: str, request_id: str, text: str) -> str:
        if text.lstrip().startswith(f"<{ENVELOPE}"):
            status = _STATUS.search(text)
            return f"收到，提议状态已更新为 {status.group(1) if status else '未知'}。"
        found = _NO_NIGHTS.search(text)
        if found and self.runner is not None:
            code = found.group(1)
            entry = {
                "rule": {
                    "id": f"ai-no-nights-{code.lower()}",
                    "template": "T03",
                    "business_label": f"{code} 不上夜班",
                    "params": {"staff": {"ids": [code]}, "shifts": {"tags_any": ["night"]}},
                },
                "meta": {"reason": "本人申请", "source_level": "personal"},
            }
            result = self.runner(
                session_id,
                "propose_rule_change",
                f"call-{request_id}",
                {"kind": "rule.create", "entry": entry, "quote": text[:500]},
            )
            self.tool_results.append(result)
            if result["status"] != "ok":
                return f"没能生成提议：{result['error']['message']}"
            item = result["items"][0]
            return f"我整理了一条规则提议：{item['readback']}。请在卡片上确认。"
        return f"（测试助手）收到：{text}"


def make_bridge(url: str | None, token: str | None) -> BridgeClient | None:
    if not url:
        return None
    if url == "fake":
        return FakeBridge()
    if not token:
        raise RuntimeError("NSCHED_BRIDGE_TOKEN is required with NSCHED_BRIDGE_URL")
    return HttpBridge(url, token)
