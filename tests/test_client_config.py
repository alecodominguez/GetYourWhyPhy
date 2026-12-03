"""GET /client-config and its JSON file (Slice 7)."""
import json

import pytest
from fastapi.testclient import TestClient

import server

DEFAULT = {"preferred_server_ids": [], "min_client_version": 3}


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "client_config.json"
    monkeypatch.setattr(server, "CLIENT_CONFIG_PATH", str(path))
    return path


def get_config():
    # Not campus-gated: clients read it from anywhere.
    r = TestClient(server.app, client=("8.8.8.8", 50000)).get("/client-config")
    assert r.status_code == 200
    return r.json()


def test_missing_file_serves_defaults(config_file):
    assert get_config() == DEFAULT


def test_file_is_read_on_every_request(config_file):
    config_file.write_text(json.dumps({"preferred_server_ids": [12345, 67890], "min_client_version": 3}))
    assert get_config() == {"preferred_server_ids": [12345, 67890], "min_client_version": 3}
    config_file.write_text(json.dumps({"preferred_server_ids": [1]}))
    assert get_config() == {"preferred_server_ids": [1], "min_client_version": 3}


@pytest.mark.parametrize("content", [
    "not json",
    json.dumps([1, 2, 3]),
    json.dumps({"preferred_server_ids": ["12345"]}),
    json.dumps({"preferred_server_ids": [0]}),
    json.dumps({"preferred_server_ids": [True]}),
    json.dumps({"preferred_server_ids": [], "min_client_version": "3"}),
])
def test_invalid_file_serves_defaults(config_file, content):
    config_file.write_text(content)
    assert get_config() == DEFAULT
