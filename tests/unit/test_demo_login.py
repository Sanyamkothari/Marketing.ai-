"""`GET /auth/demo-login`: the local demo's sign-in, filled in for you - and nowhere else.

The route answers the demo username and password only when sign-in is on, the deployment is not prod,
the request comes straight from this machine and `data/demo-login.json` exists. Every other case is the
same 404, so a deployment without the file (every real one) offers nothing.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import create_app


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("MARKETING_AI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MARKETING_AI_AUTH_MODE", "local")
    yield tmp_path


def _get(client_host: str = "127.0.0.1") -> tuple[int, dict[str, object]]:
    with TestClient(create_app(), client=(client_host, 50000)) as client:
        response = client.get("/auth/demo-login")
        return response.status_code, response.json()


def test_no_file_no_demo_sign_in(data_dir: Path) -> None:
    status, body = _get()
    assert status == 404
    assert "DEMO_LOGIN_OFF" in json.dumps(body)


def test_the_file_fills_the_sign_in_from_this_machine(data_dir: Path) -> None:
    (data_dir / "demo-login.json").write_text(json.dumps({"username": "demo", "password": "demo-EXAMPLE-1"}))
    status, body = _get()
    assert status == 200
    assert body == {"username": "demo", "password": "demo-EXAMPLE-1", "roles": []}


def test_another_machine_gets_nothing(data_dir: Path) -> None:
    (data_dir / "demo-login.json").write_text(json.dumps({"username": "demo", "password": "demo-EXAMPLE-1"}))
    status, body = _get("203.0.113.7")
    assert status == 404
    assert "demo-EXAMPLE-1" not in json.dumps(body)


def test_sign_in_off_gets_nothing(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (data_dir / "demo-login.json").write_text(json.dumps({"username": "demo", "password": "demo-EXAMPLE-1"}))
    monkeypatch.setenv("MARKETING_AI_AUTH_MODE", "off")
    status, _ = _get()
    assert status == 404


def test_a_broken_file_gets_nothing(data_dir: Path) -> None:
    (data_dir / "demo-login.json").write_text("not json")
    status, _ = _get()
    assert status == 404
