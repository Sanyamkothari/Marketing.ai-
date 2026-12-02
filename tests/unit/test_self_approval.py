"""`allow_self_approval`: a single-person pilot lets an Approver approve their own model or messages.

Off by default (the rule of DEC-862 holds); on, the trainer may decide and the decision is audited as
`self_approval`; refused on a production deployment.
"""

from __future__ import annotations

import pytest

from engine.access.roles import Principal, Role
from engine.approvals import SEPARATION_MESSAGE, is_self_decision, separation_refusal
from engine.audit.events import DETAIL_KEYS
from engine.settings import SettingsError, load_settings

ME = Principal(user_id="u-1", username="sanyam", roles=frozenset({Role.ANALYST, Role.APPROVER}), kind="user")
OTHER = Principal(user_id="u-2", username="asha", roles=frozenset({Role.APPROVER}), kind="user")


def test_by_default_the_trainer_may_not_decide() -> None:
    assert separation_refusal(ME, "u-1") == SEPARATION_MESSAGE
    assert separation_refusal(OTHER, "u-1") is None


def test_with_the_setting_the_trainer_may_decide() -> None:
    assert separation_refusal(ME, "u-1", allow_self=True) is None
    assert is_self_decision(ME, "u-1")
    assert not is_self_decision(OTHER, "u-1")
    assert not is_self_decision(None, "u-1")


def test_a_self_approval_can_be_audited() -> None:
    assert "self_approval" in DETAIL_KEYS


def test_the_setting_is_off_unless_turned_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MARKETING_AI_ALLOW_SELF_APPROVAL", raising=False)
    assert load_settings().allow_self_approval is False
    monkeypatch.setenv("MARKETING_AI_ALLOW_SELF_APPROVAL", "true")
    assert load_settings().allow_self_approval is True


def test_production_refuses_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MARKETING_AI_ENV", "prod")
    monkeypatch.setenv("MARKETING_AI_CORS_ORIGINS", '["https://example.com"]')
    monkeypatch.setenv("MARKETING_AI_ALLOW_SELF_APPROVAL", "true")
    with pytest.raises(SettingsError) as raised:
        load_settings()
    assert raised.value.env_var == "MARKETING_AI_ALLOW_SELF_APPROVAL"
