from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ai_manager.server import app

WEB_DIR = Path(__file__).resolve().parent.parent / "ai_manager" / "web"


def test_web_assets_and_core_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_MANAGER_DATA_DIR", str(tmp_path))

    for path in WEB_DIR.rglob("*"):
        if path.is_file() and path.suffix.lower() in (".js", ".html"):
            txt = path.read_text(encoding="utf-8")
            for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
                assert sink not in txt, f"Unsafe DOM sink {sink} in {path.name}"

    with TestClient(app, base_url="http://127.0.0.1:8787", headers={"X-AI-Manager": "1"}) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/agents").status_code == 200
        assert client.get("/api/settings").status_code == 200
        assert client.get("/static/js/wizard.js").status_code == 200

        r_create = client.post("/api/runs", json={"title": "Demo", "spec": "Build a todo app"})
        assert r_create.status_code == 201
        run_id = r_create.json()["id"]
        assert client.get(f"/api/runs/{run_id}").status_code == 200
