"""Интеграционные тесты HTTP API (FastAPI TestClient)."""

from __future__ import annotations


def test_health_endpoint(api_client):
    resp = api_client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "healthy"
    assert "version" in data
    assert "postgresql" in data


def test_api_info(api_client):
    resp = api_client.get("/api")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "running"
    assert body["version"] == "1.0.0"


def test_ui_root_serves_html(api_client):
    resp = api_client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")


def test_auth_login_success(api_client, tmp_path, monkeypatch):
    from core.config import settings
    from infrastructure.storage import user_store

    monkeypatch.setattr(settings, "USER_DATA_DIR", str(tmp_path / "login_users"))
    user_store.ensure_default_users()

    resp = api_client.post(
        "/api/v1/auth/login",
        json={"email": "analyst@quart.io", "password": "analyst123"},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "success"
    assert payload["data"]["access_token"]
    assert payload["data"]["user"]["role"] == "analyst"


def test_auth_login_invalid_password(api_client, tmp_path, monkeypatch):
    from core.config import settings
    from infrastructure.storage import user_store

    monkeypatch.setattr(settings, "USER_DATA_DIR", str(tmp_path / "bad_login"))
    user_store.ensure_default_users()

    resp = api_client.post(
        "/api/v1/auth/login",
        json={"email": "analyst@quart.io", "password": "wrong-password"},
    )
    assert resp.status_code == 401


def test_datasets_list_requires_auth_or_debug(api_client):
    resp = api_client.get("/api/v1/datasets/")
    # В DEBUG без токена — demo analyst (200); иначе 401
    assert resp.status_code in (200, 401)


def test_ai_models_list_endpoint(api_client, auth_headers):
    resp = api_client.get("/api/v1/analysis/ai/models", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert isinstance(body["data"], list)


def test_ai_health_with_token(api_client, auth_headers):
    resp = api_client.get("/api/v1/analysis/ai/health", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    data = body["data"]
    assert "backend" in data
    assert "sql_model" in data


def test_compare_filters_kpis_and_constant_correlation(api_client, auth_headers, tmp_path, monkeypatch):
    from core.config import settings

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    samples = b"date,region,sales,fixed\n2026-01-05,A,10,1\n2026-01-05,B,100,1\n2026-02-05,A,20,1\n2026-02-05,B,200,1\n"
    upload = api_client.post("/api/v1/datasets/upload", files={"file": ("metrics.csv", samples)}, headers=auth_headers)
    assert upload.status_code == 200
    dataset_id = upload.json()["data"]["id"]
    filters = [{"column": "region", "op": "eq", "value": "A"}]
    comparison = api_client.post(f"/api/v1/analysis/compare/{dataset_id}", headers=auth_headers, json={
        "date_col": "date",
        "period_a": {"from": "2026-01-01", "to": "2026-01-31"},
        "period_b": {"from": "2026-02-01", "to": "2026-02-28"},
        "metrics": ["sales"], "filters": filters,
    })
    assert comparison.status_code == 200
    result = comparison.json()["data"]
    assert [result["source_rows"], result["filtered_rows"]] == [4, 2]
    metric = result["metrics"][0]
    assert [metric["period_a"]["sum"], metric["period_b"]["sum"]] == [10, 20]

    kpis = api_client.post(f"/api/v1/analysis/kpis/{dataset_id}", headers=auth_headers, json={
        "definitions": {"total": {"column": "sales", "agg": "sum"}, "avg": {"column": "sales", "agg": "mean"}},
        "filters": filters,
    })
    assert kpis.status_code == 200
    assert {name: item["value"] for name, item in kpis.json()["data"]["kpis"].items()} == {"total": 30, "avg": 15}

    correlation = api_client.post(f"/api/v1/analysis/correlations/{dataset_id}", headers=auth_headers, json={})
    assert correlation.status_code == 200
    assert correlation.json()["data"]["matrix"]["sales"]["fixed"] is None


def test_debug_requires_auth_and_demo_is_local(monkeypatch):
    from fastapi.testclient import TestClient
    from core.config import Environment, settings
    from main import app

    monkeypatch.setattr(settings, "DEBUG", True)
    monkeypatch.setattr(settings, "LOCAL_DEMO_MODE", False)
    local = TestClient(app, client=("127.0.0.1", 1234))
    url = "/api/v1/analysis/ai/models"
    assert local.get(url).status_code == 401
    monkeypatch.setattr(settings, "LOCAL_DEMO_MODE", True)
    monkeypatch.setattr(settings, "ENVIRONMENT", Environment.DEVELOPMENT)
    assert local.get(url).status_code == 200
    assert local.get(url, headers={"Authorization": "Bearer invalid"}).status_code == 401
    remote = TestClient(app, client=("192.0.2.1", 1234))
    assert remote.get(url, headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 401


def test_knowledge_upload_requires_analyst(api_client, monkeypatch):
    from unittest.mock import AsyncMock

    from application.use_cases.jobs.job_service import JobService
    from core.security import SecurityService

    queue = AsyncMock(return_value={"id": "test-run", "status": "pending"})
    monkeypatch.setattr(JobService, "submit", queue)
    url = "/api/v1/knowledge/documents/upload?background=true"
    for role, expected in (("viewer", 403), ("analyst", 200), ("admin", 200)):
        token = SecurityService.create_access_token({"sub": "tester@example.com", "role": role})
        response = api_client.post(url, files={"file": ("sample.txt", b"sample")},
                                   headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == expected
        if role == "viewer":
            queue.assert_not_awaited()
    assert queue.await_count == 2
