from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ai_manager.server import app


def test_security_middleware_blocks_bad_host_and_csrf() -> None:
    bad_host_client = TestClient(app, base_url="http://evil.example.com")
    assert bad_host_client.get("/api/health").status_code == 403

    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        assert client.get("/api/health").status_code == 200
        # Missing X-AI-Manager header on mutating request
        r_no_hdr = client.post("/api/runs", json={"title": "x", "spec": "y"})
        assert r_no_hdr.status_code == 403
        # Cross-origin Origin header
        r_bad_origin = client.post(
            "/api/runs",
            json={"title": "x", "spec": "y"},
            headers={"X-AI-Manager": "1", "Origin": "https://evil.example.com"},
        )
        assert r_bad_origin.status_code == 403


def test_security_middleware_allows_configured_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_MANAGER_ALLOWED_HOSTS", "demo.example.xyz")
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", "ai-manager.onrender.com")

    with TestClient(app, base_url="https://demo.example.xyz") as client:
        assert client.get("/api/health").status_code == 200
        r_bad = client.post(
            "/api/runs",
            json={"title": "x", "spec": "y"},
            headers={"X-AI-Manager": "1", "Origin": "https://evil.example.com"},
        )
        assert r_bad.status_code == 403

    with TestClient(app, base_url="https://ai-manager.onrender.com") as render_client:
        assert render_client.get("/api/health").status_code == 200
