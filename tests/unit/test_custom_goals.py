"""Custom goals (v1 prototype): the words become a draft, the draft meets the data, the person approves it.

A small synthetic order log stands in for a client's file: 600 customers over 300 days, half of whom stop ordering
after day 200, so "won't buy in the next 60 days" has a known answer.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.main import create_app
from engine.config import load_use_case
from engine.custom_goals import store
from engine.custom_goals.build import TARGET, build_table
from engine.custom_goals.draft import draft_goal, match_ready_made, redraft
from engine.custom_goals.ground import MIN_EACH_SIDE, GroundError, find_columns, ground, read_events

START = date(2025, 1, 1)


def order_log(customers: int = 600, days: int = 300) -> str:
    rows = []
    for c in range(customers):
        stops = c % 2 == 0  # half the customers stop ordering after day 200
        for day in range(c % 7, days, 9):
            if stops and day > 200:
                break
            rows.append((f"INV{c}-{day}", f"C{c:04d}", (START + timedelta(days=day)).isoformat(), 2, 12.5))
    frame = pd.DataFrame(rows, columns=["InvoiceNo", "CustomerID", "InvoiceDate", "Quantity", "UnitPrice"])
    return frame.to_csv(index=False)


@pytest.fixture
def events():  # type: ignore[no-untyped-def]
    return read_events(io.StringIO(order_log()))


# --- pass 1: the words -------------------------------------------------------------------------------------------------


def test_the_words_become_a_draft_with_its_window_and_who() -> None:
    draft = draft_goal("Find customers who bought in the last 3 months but won't buy in the next 2 months")
    assert (draft.outcome, draft.action, draft.window_days, draft.lookback_days) == (
        "does_not_happen",
        "buy",
        60,
        90,
    )
    assert (
        draft.sentence
        == "Predict customers who bought in the last 90 days and won't buy in the next 60 days."
    )
    assert draft.notes == ()


def test_unclear_words_take_defaults_and_say_so() -> None:
    draft = draft_goal("customers likely to leave")
    assert (draft.outcome, draft.window_days, draft.lookback_days) == ("does_not_happen", 60, 90)
    assert any("No time window" in note for note in draft.notes)
    assert draft_goal("who will buy in the next month").window_days == 30
    comeback = draft_goal("stopped buying but might come back within 90 days")
    assert (comeback.outcome, comeback.action) == ("happens", "come back")
    assert any("win-back" in note for note in comeback.notes), "the limitation is said, not hidden"


def test_an_edit_keeps_to_the_offered_options() -> None:
    draft = redraft(draft_goal("won't buy in the next 2 months"), window_days=44, lookback_days=None)
    assert draft.window_days == 30 and draft.lookback_days is None
    assert "in the next 30 days" in draft.sentence


def test_a_ready_made_goal_that_fits_is_offered_first() -> None:
    goals = [
        (
            "telco-churn",
            "Keep customers likely to leave",
            "Scores every subscriber on how likely they are to leave",
        ),
        (
            "win-back-campaign",
            "Win back lapsed customers",
            "Ranks churned customers by how likely an offer is to bring them back",
        ),
    ]
    assert [m.id for m in match_ready_made("customers likely to leave", goals)] == ["telco-churn"]
    assert (
        match_ready_made(
            "Find customers who bought in the last 3 months but won't buy in the next 2 months", goals
        )
        == ()
    )


# --- pass 2: the data --------------------------------------------------------------------------------------------------


def test_the_columns_are_found_by_name() -> None:
    cols = find_columns(["InvoiceNo", "CustomerID", "InvoiceDate", "Quantity", "UnitPrice"])
    assert (cols.entity, cols.date, cols.order, cols.quantity, cols.unit_price) == (
        "CustomerID",
        "InvoiceDate",
        "InvoiceNo",
        "Quantity",
        "UnitPrice",
    )
    with pytest.raises(GroundError) as raised:
        find_columns(["name", "city"])
    assert raised.value.code == "NO_CUSTOMER_COLUMN"


def test_grounding_counts_the_customers_and_the_outcome(events) -> None:  # type: ignore[no-untyped-def]
    ev, cols = events
    result = ground(ev, cols, draft_goal("bought in the last 3 months and won't buy in the next 2 months"))
    # the snapshot is day 238 (the last day, 298, minus 60): everyone ordered in the 90 days before it,
    # and the half who stopped at day 200 do not order after it
    assert result.matches == 600
    assert result.positives == 300
    assert result.ready is True
    assert [c.code for c in result.checks] == ["HISTORY", "ENOUGH_EXAMPLES", "NO_SENSITIVE_DATA"]


def test_too_little_to_learn_from_comes_with_one_click_fixes() -> None:
    ev, cols = read_events(io.StringIO(order_log(customers=150)))
    result = ground(ev, cols, draft_goal("bought in the last 3 months and won't buy in the next 2 months"))
    assert result.ready is False
    assert next(c for c in result.checks if c.code == "ENOUGH_EXAMPLES").ok is False
    assert all(
        f.positives >= MIN_EACH_SIDE and f.matches - f.positives >= MIN_EACH_SIDE for f in result.fixes
    )


def test_the_table_measures_signals_before_the_snapshot_only(events) -> None:  # type: ignore[no-untyped-def]
    ev, _ = events
    table = build_table(ev, draft_goal("bought in the last 3 months and won't buy in the next 2 months"))
    assert len(table) == 600
    assert table[TARGET].sum() == 300
    assert (table["days_since_last"] >= 0).all(), "no order after the snapshot is counted"
    assert {"spend_total", "orders_90d"} <= set(table.columns)


# --- approval: the saved goal is an ordinary goal ------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("MARKETING_AI_DATA_DIR", str(tmp_path))
    with TestClient(create_app()) as test_client:
        yield test_client


def test_draft_ground_approve_through_the_api(client: TestClient) -> None:
    upload = client.post(
        "/uploads",
        files={"file": ("orders.csv", order_log().encode(), "text/csv")},
        data={"use_case": "retail-win-back"},
    )
    assert upload.status_code == 201, upload.text
    upload_id = upload.json()["upload_id"]
    draft = client.post(
        "/goal-drafts", json={"text": "bought in the last 3 months and won't buy in the next 2 months"}
    ).json()["draft"]
    grounded = client.post("/goal-drafts/ground", json={"draft": draft, "upload_id": upload_id}).json()
    assert (grounded["matches"], grounded["positives"], grounded["ready"]) == (600, 300, True)

    actions = {"high": "Retention offer", "medium": "Reminder e-mail", "low": "No action"}
    changed = client.post(
        "/custom-goals",
        json={"draft": draft, "upload_id": upload_id, "sentence": "something else", "actions": actions},
    )
    assert changed.status_code == 422 and changed.json()["detail"]["code"] == "SENTENCE_CHANGED"

    approved = client.post(
        "/custom-goals",
        json={
            "draft": draft,
            "upload_id": upload_id,
            "sentence": draft["sentence"],
            "actions": actions,
            "stage": "Retain",
        },
    )
    assert approved.status_code == 201, approved.text
    goal = approved.json()["goal"]
    assert goal["id"].startswith("custom-") and goal["sentence"] == draft["sentence"]
    assert goal["prepared_upload_id"] == approved.json()["upload"]["upload_id"]
    config = load_use_case(goal["id"])
    assert config.target.column == TARGET
    assert [b.action for b in config.actions.bands] == ["Retention offer", "Reminder e-mail", "No action"]
    assert client.get(f"/use-cases/{goal['id']}").status_code == 200
    assert [g["id"] for g in client.get("/custom-goals").json()["goals"]] == [goal["id"]]
    assert store.custom_goal_path(goal["id"]).parent == Path(store.custom_goals_dir())


def test_a_summary_table_is_refused_with_a_plain_reason() -> None:
    """A table with one row per customer on one date (like a custom goal's own table) is not an order history."""
    summary = "customer_id,snapshot_date,orders_total,spend_total\nC1,2011-10-10,5,100\nC2,2011-10-10,2,40\n"
    with pytest.raises(GroundError) as raised:
        read_events(io.StringIO(summary))
    assert raised.value.code == "NOT_AN_ORDER_LOG"
    assert "one row per order" in raised.value.message


def test_a_count_column_is_never_read_as_an_amount() -> None:
    cols = find_columns(["customer_id", "order_date", "orders_total", "order_value"])
    assert cols.amount == "order_value"


def test_an_edit_drops_the_note_about_the_default_it_replaced() -> None:
    draft = draft_goal("customers likely to leave")
    assert any(n.startswith("No time window") for n in draft.notes)
    edited = redraft(draft, window_days=120)
    assert not any(n.startswith("No time window") for n in edited.notes)
    assert any(n.startswith("To stop doing") for n in edited.notes), "the look-back note still applies"
    comeback = draft_goal("stopped buying but might come back within 90 days")
    assert not any(n.startswith("Everyone") for n in redraft(comeback, lookback_days=90).notes)


def test_goal_with_no_recognisable_action_says_so() -> None:
    from engine.custom_goals.draft import draft_goal

    assert any("could not tell what customers should do" in n for n in draft_goal("asdf qwerty").notes)
    assert not any("could not tell" in n for n in draft_goal("Customers who will buy in 30 days").notes)


def test_a_custom_goal_is_gated_by_marketing_consent() -> None:
    """Custom goals build contact lists, so the DPDP consent ledger applies to them as to ready-made goals."""
    from engine.privacy.config import CUSTOM_GOAL_PURPOSE, load_privacy_config

    privacy = load_privacy_config()
    assert privacy.purpose_for("custom-customers-who-won-t-buy-in-60-days-0a95") == CUSTOM_GOAL_PURPOSE
    assert (
        privacy.purpose_for("telco-churn") == "marketing_communication"
    ), "listed goals keep their own purpose"
    assert privacy.purpose_for("not-a-goal") is None
