"""S08 T1.5: the API serves the built web app (single port for browser tests and pilots)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from nsched_api.app import create_app
from nsched_api.settings import Settings


def test_serves_web_dist_with_spa_fallback(tmp_path: Path, app_dsn: str) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>排班</title>", "utf-8")
    (tmp_path / "assets" / "app.js").write_text("console.log(1)", "utf-8")
    app = create_app(Settings(database_dsn=app_dsn, web_dist=str(tmp_path)))
    with TestClient(app) as client:
        assert "排班" in client.get("/").text
        js = client.get("/assets/app.js")
        assert js.status_code == 200 and "javascript" in js.headers["content-type"]
        assert "排班" in client.get("/periods/123").text  # client-side route
        api = client.get("/api/v1/nope")
        assert api.status_code == 404 and api.headers["content-type"].startswith(
            "application/problem+json"
        )
        assert client.get("/../secret").status_code in (200, 404)
        assert "排班" not in client.get("/assets/missing.js").text
