"""A real API process may die after transport acceptance without losing recovery."""

import json
import multiprocessing
import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from http.client import RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import monotonic

import uvicorn
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from test_ai import app, fake, start
from wardkit import small_ward

from nsched_api.app import create_app
from nsched_api.domain import message_previews
from nsched_api.pgcluster import free_port
from nsched_api.settings import Settings

__all__ = ["app"]


def run_isolated_api(settings: Settings, port: int) -> None:
    uvicorn.run(create_app(settings), host="127.0.0.1", port=port, log_level="critical")


def test_killed_api_recovers_committed_claim_and_lost_receipt(
    app: FastAPI, head: Api, world: World, monkeypatch
) -> None:
    ward = small_ward(head, world)
    session = start(head, ward)
    base = f"{ward.base}/ai/sessions/{session['id']}"
    preview = head.post(f"{base}/message-previews", {"text": "请检查夜班公平"}).json()
    entered, release = Event(), Event()
    attempts = []
    prompt = fake(app).prompt

    class Transport(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            sid = self.path.split("/")[2]
            attempts.append((sid, payload["requestId"], payload["text"], payload["context"]))
            prompt(*attempts[-1])
            entered.set()
            if not release.wait(20):
                return
            try:
                self.send_response(202)
                self.end_headers()
                self.wfile.write(b"{}")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # The API process really was terminated before its receipt.

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Transport)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = free_port()
    settings = replace(app.state.settings, bridge_url=f"http://127.0.0.1:{server.server_port}")
    child = multiprocessing.get_context("spawn").Process(
        target=run_isolated_api, args=(settings, port)
    )
    child.start()
    try:
        deadline = monotonic() + 15
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                assert child.is_alive(), "isolated API exited before listening"
                assert monotonic() < deadline, "isolated API never listened"
                Event().wait(0.02)

        def send() -> int | None:
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1{base}/messages",
                data=json.dumps({"preview_id": preview["id"]}).encode(),
                headers={**head.headers("killed-process"), "Content-Type": "application/json"},
            )
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    request, timeout=20
                ) as response:
                    return response.status
            except (RemoteDisconnected, ConnectionError, urllib.error.URLError):
                return None

        with ThreadPoolExecutor(max_workers=1) as pool:
            sending = pool.submit(send)
            assert entered.wait(10), "isolated confirmation did not reach transport"
            child.terminate()
            child.join(timeout=10)
            assert not child.is_alive()
            assert sending.result(timeout=10) is None
        assert_problem(
            head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="killed-process"),
            409,
            "AI_PREVIEW_SENDING",
        )
        later = datetime.fromisoformat(preview["expires_at"]) + timedelta(seconds=1)
        monkeypatch.setattr(message_previews, "utc_now", lambda: later)

        def retry_prompt(*args) -> None:
            attempts.append(args)
            prompt(*args)

        monkeypatch.setattr(fake(app), "prompt", retry_prompt)
        retried = head.post(f"{base}/messages", {"preview_id": preview["id"]}, key="killed-process")
        assert retried.status_code == 202, retried.text
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        users = [
            m.text for c in fake(app).sessions.values() for m in c.messages if m.role == "user"
        ]
        assert users == [preview["model_text"]]
    finally:
        release.set()
        if child.is_alive():
            child.terminate()
        child.join(timeout=10)
        assert not child.is_alive()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()
