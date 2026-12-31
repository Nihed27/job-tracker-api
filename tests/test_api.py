import json

import fakeredis
import pytest
import redis
from fastapi.testclient import TestClient

from app import main


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "db", fakeredis.FakeRedis(decode_responses=True))
    return TestClient(main.app)


def add(client, company="Vermeg", **extra):
    return client.post("/applications", json={"company": company, "position": "PFE", **extra})


def test_create_then_read(client):
    created = add(client)
    assert created.status_code == 201
    assert created.json()["status"] == "draft"
    assert client.get(f"/applications/{created.json()['id']}").json() == created.json()


@pytest.mark.parametrize("extra", [{"status": "unknown"}, {"company": ""}, {"position": "x" * 101}])
def test_invalid_input_is_rejected(client, extra):
    body = {"company": "Vermeg", "position": "PFE", **extra}
    assert client.post("/applications", json=body).status_code == 422


def test_list_can_be_filtered(client):
    add(client, "A", status="sent")
    add(client, "B")
    assert [i["company"] for i in client.get("/applications").json()] == ["A", "B"]
    assert [i["company"] for i in client.get("/applications?status=sent").json()] == ["A"]


def test_update_status_and_stats(client):
    app_id = add(client).json()["id"]
    updated = client.patch(f"/applications/{app_id}", json={"status": "interview"})
    assert updated.json()["status"] == "interview"
    assert client.get("/stats").json()["interview"] == 1


def test_delete(client):
    app_id = add(client).json()["id"]
    assert client.delete(f"/applications/{app_id}").status_code == 204
    assert client.delete(f"/applications/{app_id}").status_code == 404


def test_missing_application(client):
    assert client.get("/applications/999").status_code == 404
    assert client.patch("/applications/999", json={"status": "sent"}).status_code == 404


def test_health_and_ready(client):
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200


def test_storage_failure_returns_503(client, monkeypatch):
    def fail(*args):
        raise redis.ConnectionError("down")

    monkeypatch.setattr(main.db, "hvals", fail)
    monkeypatch.setattr(main.db, "ping", fail)
    assert client.get("/applications").status_code == 503
    assert client.get("/ready").status_code == 503
    assert client.get("/health").status_code == 200


def test_metrics_use_route_template(client):
    client.get("/applications/999")
    assert 'path="/applications/{app_id}",status="404"' in client.get("/metrics").text


def test_log_is_json_with_trace_id(client, capsys, monkeypatch):
    from app.telemetry import _handler

    monkeypatch.setattr(_handler, "stream", __import__("sys").stdout)
    response = client.get("/stats")
    entry = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (entry["path"], entry["status"]) == ("/stats", 200)
    assert entry["trace_id"] == response.headers["X-Trace-Id"] != "0" * 32


def test_update_does_not_restore_a_deleted_application(client, monkeypatch):
    app_id = add(client).json()["id"]
    real_load = main.load

    def load_then_delete(*args):
        item = real_load(*args)
        main.db.hdel(main.KEY, str(app_id))  # another request deletes it at this moment
        return item

    monkeypatch.setattr(main, "load", load_then_delete)
    assert client.patch(f"/applications/{app_id}", json={"status": "sent"}).status_code == 404
    assert client.get("/applications").json() == []


@pytest.mark.parametrize("path", ["/applications", "/health", "/openapi.json", "/unknown"])
def test_security_headers_are_always_present(client, path):
    headers = client.get(path).headers
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
