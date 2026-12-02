"""Two campaigns made the same day for one goal get different default names; stored names are not touched."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from engine.measurement.cycle import _unused_default_name

START = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)
CONFIG: Any = SimpleNamespace(id="targeted_ad", name="Targeted Advertisement")


class _Store:
    def __init__(self, *names: str) -> None:
        self.names = names
        self.asked: dict[str, Any] = {}

    def list(self, **kwargs: Any) -> tuple[Any, ...]:
        self.asked = kwargs
        return tuple(SimpleNamespace(name=n) for n in self.names)


def _name(*taken: str) -> str:
    store = _Store(*taken)
    return _unused_default_name(store, CONFIG, START)  # type: ignore[arg-type]


def test_the_first_campaign_of_the_day_keeps_the_plain_name() -> None:
    assert _name() == "Targeted Advertisement, 16 Oct 2026"
    assert _name("Targeted Advertisement, 15 Oct 2026") == "Targeted Advertisement, 16 Oct 2026"


def test_the_second_and_third_are_numbered() -> None:
    base = "Targeted Advertisement, 16 Oct 2026"
    assert _name(base) == f"{base} (2)"
    assert _name(base, f"{base} (2)") == f"{base} (3)"


def test_it_asks_for_every_campaign_of_the_goal() -> None:
    store = _Store()
    _unused_default_name(store, CONFIG, START)  # type: ignore[arg-type]
    assert store.asked == {"use_case_id": "targeted_ad", "limit": None}


def test_a_campaign_is_named_for_its_goal_as_the_screens_name_it() -> None:
    """A new campaign's name says what the person clicked ("Bring back shoppers who stopped buying"), not the
    engine's configured name ("Retail Win-back"), so the Campaigns list never shows one campaign under two names.
    """
    win_back: Any = SimpleNamespace(id="retail-win-back", name="Retail Win-back")
    store = _Store()
    assert _unused_default_name(store, win_back, START) == "Bring back shoppers who stopped buying, 16 Oct 2026"  # type: ignore[arg-type]
    churn: Any = SimpleNamespace(id="telco-churn", name="Telco Customer Churn")
    assert _unused_default_name(store, churn, START) == "Keep customers likely to leave, 16 Oct 2026"  # type: ignore[arg-type]


def test_numbering_works_on_the_goals_screen_name() -> None:
    win_back: Any = SimpleNamespace(id="retail-win-back", name="Retail Win-back")
    base = "Bring back shoppers who stopped buying, 16 Oct 2026"
    assert _unused_default_name(_Store(base), win_back, START) == f"{base} (2)"  # type: ignore[arg-type]


def test_a_goal_with_no_screen_name_keeps_its_configured_name() -> None:
    odd: Any = SimpleNamespace(id="a-goal-nobody-named", name="Some Configured Name")
    assert _unused_default_name(_Store(), odd, START) == "Some Configured Name, 16 Oct 2026"  # type: ignore[arg-type]
