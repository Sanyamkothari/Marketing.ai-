"""`/auth/setup` and `PUT /organisation`: one installation, one organisation, set up from the browser once.

The setup form names the organisation and creates its first Admin while nobody has an account. It works
once, only from this machine, and never on a production deployment; after that `/auth/me` carries the
organisation's name and only an Admin can rename it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import create_app

PASSWORD = "setup-EXAMPLE-pass-1"


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("MARKETING_AI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MARKETING_AI_AUTH_MODE", "local")
    yield tmp_path


def _client(host: str = "127.0.0.1") -> TestClient:
    return TestClient(create_app(), client=(host, 50000))


def _body(**changes: str) -> dict[str, str]:
    return {"organisation": "  Acme   Retail ", "username": "asha", "password": PASSWORD, **changes}


def test_a_fresh_installation_needs_setup_and_it_signs_the_admin_in(data_dir: Path) -> None:
    with _client() as client:
        assert client.get("/auth/setup").json() == {
            "needed": True,
            "available": True,
            "reason": None,
            "organisation": None,
        }
        response = client.post("/auth/setup", json=_body(display_name="Asha"))
        assert response.status_code == 201, response.text
        login = response.json()
        assert set(login["principal"]["roles"]) == {"admin", "analyst", "approver", "viewer"}
        me = client.get("/auth/me", headers={"Authorization": f"Bearer {login['token']}"}).json()
        assert me["organisation"] == "Acme Retail"
        assert me["principal"]["display_name"] == "Asha"
        assert client.get("/auth/setup").json()["needed"] is False


def test_setup_works_once(data_dir: Path) -> None:
    with _client() as client:
        assert client.post("/auth/setup", json=_body()).status_code == 201
        again = client.post("/auth/setup", json=_body(username="mallory"))
        assert again.status_code == 409
        assert again.json()["detail"]["code"] == "SETUP_DONE"
        assert (
            client.post("/auth/login", json={"username": "mallory", "password": PASSWORD}).status_code == 401
        )


def test_another_machine_cannot_set_up(data_dir: Path) -> None:
    with _client("203.0.113.7") as client:
        status = client.get("/auth/setup").json()
        assert status["needed"] is True and status["available"] is False
        assert "scripts.create_user" in status["reason"]
        refused = client.post("/auth/setup", json=_body())
        assert refused.status_code == 403
        assert refused.json()["detail"]["code"] == "SETUP_NOT_HERE"
    with _client() as client:
        assert client.get("/auth/setup").json()["needed"] is True  # nothing was created


def test_a_bad_name_or_password_creates_nothing(data_dir: Path) -> None:
    with _client() as client:
        blank = client.post("/auth/setup", json=_body(organisation="   "))
        assert blank.status_code == 422
        assert blank.json()["detail"]["code"] == "ORGANISATION_NAME_INVALID"
        short = client.post("/auth/setup", json=_body(password="short"))
        assert short.status_code == 422
        status = client.get("/auth/setup").json()
        assert status == {"needed": True, "available": True, "reason": None, "organisation": None}


def test_sign_in_off_needs_no_setup(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MARKETING_AI_AUTH_MODE", "off")
    with _client() as client:
        assert client.get("/auth/setup").json()["needed"] is False
        assert client.post("/auth/setup", json=_body()).status_code == 409


def test_only_an_admin_renames_the_organisation(data_dir: Path) -> None:
    with _client() as client:
        token = client.post("/auth/setup", json=_body()).json()["token"]
        admin = {"Authorization": f"Bearer {token}"}
        viewer = client.post(
            "/users", headers=admin, json={"username": "vik", "password": PASSWORD, "roles": ["viewer"]}
        )
        assert viewer.status_code == 201, viewer.text
        vik = client.post("/auth/login", json={"username": "vik", "password": PASSWORD}).json()["token"]
        refused = client.put(
            "/organisation", headers={"Authorization": f"Bearer {vik}"}, json={"name": "Nope"}
        )
        assert refused.status_code == 403
        renamed = client.put("/organisation", headers=admin, json={"name": "Acme Group"})
        assert renamed.status_code == 200 and renamed.json() == {"name": "Acme Group"}
        me = client.get("/auth/me", headers={"Authorization": f"Bearer {vik}"}).json()
        assert me["organisation"] == "Acme Group"  # the person the Admin added sees the same organisation


def test_a_requested_account_waits_for_an_admin(data_dir: Path) -> None:
    with _client("203.0.113.7") as client:  # any machine may ask
        assert (
            client.post("/auth/request-account", json={"username": "xyz", "password": PASSWORD}).status_code
            == 409
        )
    with _client() as client:
        admin = {"Authorization": f"Bearer {client.post('/auth/setup', json=_body()).json()['token']}"}
    with _client("203.0.113.7") as client:
        asked = client.post(
            "/auth/request-account", json={"username": "ravi", "password": PASSWORD, "display_name": "Ravi"}
        )
        assert asked.status_code == 202, asked.text
        assert client.post("/auth/login", json={"username": "ravi", "password": PASSWORD}).status_code == 401
        taken = client.post("/auth/request-account", json={"username": "asha", "password": PASSWORD})
        assert taken.status_code == 409
        users = client.get("/users", headers=admin).json()["users"]
        ravi = next(user for user in users if user["username"] == "ravi")
        assert (
            ravi["disabled"] is True and ravi["created_by"] == "self:request" and ravi["roles"] == ["viewer"]
        )
        let_in = client.patch(
            f"/users/{ravi['user_id']}", headers=admin, json={"roles": ["analyst"], "disabled": False}
        )
        assert let_in.status_code == 200
        assert client.post("/auth/login", json={"username": "ravi", "password": PASSWORD}).status_code == 200


def test_the_demo_link_picks_a_demo_account_by_role(data_dir: Path) -> None:
    (data_dir / "demo-login.json").write_text(
        '{"username": "lead", "password": "lead-EXAMPLE-1",'
        ' "accounts": {"admin": {"username": "boss", "password": "boss-EXAMPLE-1"}}}'
    )
    with _client() as client:
        assert client.get("/auth/demo-login").json() == {
            "username": "lead",
            "password": "lead-EXAMPLE-1",
            "roles": ["admin"],
        }
        assert client.get("/auth/demo-login?as=admin").json()["username"] == "boss"
        assert client.get("/auth/demo-login?as=nobody").status_code == 404
    with _client("203.0.113.7") as client:
        assert client.get("/auth/demo-login?as=admin").status_code == 404
