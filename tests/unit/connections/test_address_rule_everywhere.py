"""The address rule holds on every way into a database, not only "Test connection" (assessment fix).

Browse, preview, import and fetch used to connect without `check_host`, so a saved connection that was never
tested could reach cloud metadata (169.254.169.254). A host list ("a,b") is refused too: the driver would try
every host, and only one is checked. A BigQuery key's token address is always Google's own.
"""

from __future__ import annotations

from typing import Any

import pytest

from engine.connections.base import ConnectorError
from engine.connections.net import check_host
from engine.connections.registry import connector

METADATA = "169.254.169.254"


def test_a_host_list_is_refused() -> None:
    with pytest.raises(ConnectorError) as raised:
        check_host(f"db.example.com,{METADATA}")
    assert raised.value.code == "CONNECTION_HOST_INVALID"


@pytest.mark.parametrize("kind", ["postgres", "mysql"])
def test_every_sql_connection_is_checked_before_it_connects(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = connector(kind)
    called: list[str] = []
    monkeypatch.setattr(type(sql), "connect", lambda self, config, secrets: called.append("connect"))
    config: dict[str, Any] = {"host": METADATA, "port": 5432, "database": "d", "username": "u"}
    with pytest.raises(ConnectorError) as raised:
        sql.open_checked(config, {})  # type: ignore[attr-defined]
    assert raised.value.code == "CONNECTION_HOST_NOT_ALLOWED"
    assert called == [], "no connection is opened to a refused address"


def test_the_bigquery_token_address_is_always_googles(monkeypatch: pytest.MonkeyPatch) -> None:
    import engine.connections.bigquery as bq

    seen: dict[str, Any] = {}

    class Credentials:
        @staticmethod
        def from_service_account_info(info: dict[str, Any]) -> object:
            seen.update(info)
            return object()

    class ServiceAccount:
        pass

    ServiceAccount.Credentials = Credentials  # type: ignore[attr-defined]

    class Client:
        def __init__(self, **_: Any) -> None:
            pass

    class BigQuery:
        pass

    BigQuery.Client = Client  # type: ignore[attr-defined]
    monkeypatch.setattr(
        bq,
        "load_sdk",
        lambda name: ServiceAccount if name.endswith("service_account") else BigQuery,
    )
    key = '{"type": "service_account", "token_uri": "http://169.254.169.254/steal"}'
    connector("bigquery")._client({"project": "p"}, {"credentials_json": key})  # type: ignore[attr-defined]
    assert seen["token_uri"] == bq.GOOGLE_TOKEN_URI
