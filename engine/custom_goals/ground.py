"""Pass 2: a draft meets the customer's order or activity log.

Which columns it reads (a customer ID, a date, an amount when there is one), how much history the file holds, how many
customers the "who is included" rule keeps at the snapshot date, how often the outcome happened in the window after
it, and whether that is enough to learn from. When it is not, each problem comes with the changes that fix it and the
numbers they would give, so the review card can offer them as one click.

The snapshot date is the file's last date minus the window: the latest date whose whole window the file can see.
Nothing here leaves the installation, and only counts and dates are returned, never a customer's rows.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import pandas as pd
from pydantic import Field

from engine.config import StrictBase
from engine.custom_goals.draft import LOOKBACKS, WINDOWS, GoalDraft, redraft

#: The fewest customers each side of the outcome needs before a model can learn the difference.
MIN_EACH_SIDE: Final[int] = 100
#: The history a snapshot needs before it, when the goal includes everyone (no look-back).
MIN_HISTORY_DAYS: Final[int] = 30

_ID = re.compile(
    r"(customer|client|user|member|account|shopper|subscriber|buyer|contact)[ _-]?(id|no|number|key)?$|^id$",
    re.I,
)
_DATE = re.compile(r"(date|time|timestamp|_at|created|ordered|day)$", re.I)
_AMOUNT = re.compile(r"(amount|revenue|sales|spend|total|value|price|net)$", re.I)
_COUNT = re.compile(r"^(orders|num|n|count|number|qty|quantity|items?|visits?)[ _-]|[ _-](count|cnt)$", re.I)
_QTY = re.compile(r"^(qty|quantity|units|items)$", re.I)
_UNIT_PRICE = re.compile(r"(unit[ _-]?price|price)$", re.I)
_ORDER = re.compile(r"(invoice|order|transaction|receipt|basket)[ _-]?(no|id|number)?$", re.I)


class Columns(StrictBase):
    """The columns a custom goal reads, as found in the file."""

    entity: str
    date: str
    order: str | None = None
    amount: str | None = None
    quantity: str | None = None
    unit_price: str | None = None


class Check(StrictBase):
    code: str
    ok: bool
    message: str


class Fix(StrictBase):
    """One change that would fix a failed check, with the numbers it gives."""

    label: str
    window_days: int
    lookback_days: int | None
    matches: int
    positives: int


class Grounding(StrictBase):
    """What the draft looks like on the customer's data."""

    draft: GoalDraft
    columns: Columns
    rows: int
    customers: int
    history_start: str
    history_end: str
    history_days: int
    snapshot_date: str
    matches: int = Field(description="Customers the 'who is included' rule keeps at the snapshot.")
    positives: int = Field(description="Of those, how many did what the goal predicts.")
    rate: float = Field(description="positives / matches.")
    ready: bool = Field(description="Every check passed: the goal can be approved.")
    checks: tuple[Check, ...]
    fixes: tuple[Fix, ...] = ()


class GroundError(Exception):
    """The file cannot carry a custom goal (no ID or date column, no dated rows)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def find_columns(names: Sequence[str], frame: pd.DataFrame | None = None) -> Columns:
    """The ID, date, order and amount columns, by name; a date column must also parse as dates."""

    def first(
        pattern: re.Pattern[str], exclude: frozenset[str | None] | set[str | None] = frozenset()
    ) -> str | None:
        for name in names:
            if name not in exclude and pattern.search(name.strip()):
                return name
        return None

    entity = first(_ID)
    order = first(_ORDER, {entity} if entity else set())
    date = None
    for name in names:
        if name in (entity, order) or not _DATE.search(name.strip()):
            continue
        if frame is None or pd.to_datetime(frame[name].head(200), errors="coerce").notna().mean() > 0.8:
            date = name
            break
    if entity is None:
        raise GroundError(
            "NO_CUSTOMER_COLUMN", "The file has no column that names the customer (such as customer_id)."
        )
    if date is None:
        raise GroundError(
            "NO_DATE_COLUMN",
            "The file has no date column: a custom goal needs the date of each order or visit.",
        )
    used = {entity, date, order}
    # a count ("orders_total", "num_items") is not an amount, however its name ends
    counts = {n for n in names if _COUNT.search(n.strip())}
    amount = first(_AMOUNT, used | counts | {n for n in names if _UNIT_PRICE.search(n)})
    quantity = first(_QTY, used)
    unit_price = first(_UNIT_PRICE, used)
    return Columns(
        entity=entity, date=date, order=order, amount=amount, quantity=quantity, unit_price=unit_price
    )


@dataclass(frozen=True)
class Events:
    """One row per event (an order or a visit): customer, day, and its value when the file has one."""

    frame: pd.DataFrame  # columns: entity, day, value
    rows: int


def read_events(path_or_buffer: object, *, sample_rows: int | None = None) -> tuple[Events, Columns]:
    """The events of an order or activity log, one per order when the file names orders."""
    raw = pd.read_csv(path_or_buffer, dtype=str, nrows=sample_rows, keep_default_na=False)  # type: ignore[call-overload]
    columns = find_columns(list(raw.columns), raw)
    frame = pd.DataFrame(
        {
            "entity": raw[columns.entity].str.strip(),
            "day": pd.to_datetime(raw[columns.date], errors="coerce").dt.normalize(),
        }
    )
    if columns.amount:
        frame["value"] = pd.to_numeric(raw[columns.amount], errors="coerce")
    elif columns.quantity and columns.unit_price:
        frame["value"] = pd.to_numeric(raw[columns.quantity], errors="coerce") * pd.to_numeric(
            raw[columns.unit_price], errors="coerce"
        )
    if columns.order:
        frame["order"] = raw[columns.order].str.strip()
    frame = frame[(frame["entity"] != "") & frame["day"].notna()]
    if columns.order:
        # one row per order: a returned or cancelled line (a negative value) is not an order
        if "value" in frame:
            frame = frame[frame["value"].fillna(0) >= 0]
        agg: dict[str, tuple[str, str]] = {"day": ("day", "min")}
        if "value" in frame:
            agg["value"] = ("value", "sum")
        frame = frame.groupby(["entity", "order"], as_index=False).agg(**agg).drop(columns=["order"])
    if not frame.empty and frame["day"].nunique() <= 1:
        raise GroundError(
            "NOT_AN_ORDER_LOG",
            "This file has every row on one date, like a summary with one row per customer. "
            "Choose the file with one row per order or visit, such as your order history.",
        )
    if frame.empty:
        raise GroundError(
            "NO_DATED_ROWS", "No row of the file has both a customer and a date that can be read."
        )
    return Events(frame=frame.reset_index(drop=True), rows=len(raw)), columns


def _numbers(
    events: pd.DataFrame, end: pd.Timestamp, draft: GoalDraft
) -> tuple[pd.Timestamp, pd.Index, pd.Series]:
    """The snapshot, the customers included at it, and for each whether the goal's outcome is 1."""
    snapshot = end - pd.Timedelta(days=draft.window_days)
    before = events[events["day"] <= snapshot]
    if draft.lookback_days:
        recent = before[before["day"] > snapshot - pd.Timedelta(days=draft.lookback_days)]
        included = pd.Index(recent["entity"].unique())
    else:
        included = pd.Index(before["entity"].unique())
    after = events[(events["day"] > snapshot) & (events["day"] <= end)]
    did = pd.Series(included.isin(after["entity"].unique()), index=included)
    outcome = did if draft.outcome == "happens" else ~did
    return snapshot, included, outcome.astype(int)


def ground(events: Events, columns: Columns, draft: GoalDraft) -> Grounding:
    """The draft's numbers on this file, its checks, and one-click fixes for a check that fails."""
    frame = events.frame
    start, end = frame["day"].min(), frame["day"].max()
    snapshot, included, outcome = _numbers(frame, end, draft)
    positives = int(outcome.sum())
    matches = len(included)
    negatives = matches - positives
    history_before = int((snapshot - start).days)
    needed_history = draft.lookback_days or MIN_HISTORY_DAYS
    checks = (
        Check(
            code="HISTORY",
            ok=history_before >= needed_history,
            message=(
                f"The file covers {int((end - start).days)} days; the snapshot leaves {history_before} days before it"
                + (
                    " — enough."
                    if history_before >= needed_history
                    else f", and the goal needs {needed_history}."
                )
            ),
        ),
        Check(
            code="ENOUGH_EXAMPLES",
            ok=positives >= MIN_EACH_SIDE and negatives >= MIN_EACH_SIDE,
            message=(
                f"{positives:,} customers did it and {negatives:,} did not"
                + (
                    " — enough to learn from."
                    if positives >= MIN_EACH_SIDE and negatives >= MIN_EACH_SIDE
                    else f"; each side needs at least {MIN_EACH_SIDE}."
                )
            ),
        ),
        Check(
            code="NO_SENSITIVE_DATA",
            ok=True,
            message="Only the customer ID, dates and amounts are used: no personal or sensitive column.",
        ),
    )
    ready = all(c.ok for c in checks)
    fixes: tuple[Fix, ...] = ()
    if not ready:
        fixes = _fixes(frame, start, end, draft)
    return Grounding(
        draft=draft,
        columns=columns,
        rows=events.rows,
        customers=int(frame["entity"].nunique()),
        history_start=start.date().isoformat(),
        history_end=end.date().isoformat(),
        history_days=int((end - start).days),
        snapshot_date=snapshot.date().isoformat(),
        matches=matches,
        positives=positives,
        rate=round(positives / matches, 4) if matches else 0.0,
        ready=ready,
        checks=checks,
        fixes=fixes,
    )


def _fixes(frame: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, draft: GoalDraft) -> tuple[Fix, ...]:
    """Up to three changes (window, then who is included) that pass every check, the closest to the draft first."""
    options: list[tuple[int, Fix]] = []
    lookbacks: list[int | None] = [
        draft.lookback_days,
        *[lb for lb in LOOKBACKS if lb != draft.lookback_days],
    ]
    if draft.outcome == "happens":
        lookbacks.append(None)
    for window in WINDOWS:
        for lookback in lookbacks:
            if (window, lookback) == (draft.window_days, draft.lookback_days):
                continue
            candidate = redraft(draft, window_days=window, lookback_days=lookback)
            snapshot, included, outcome = _numbers(frame, end, candidate)
            pos = int(outcome.sum())
            if (snapshot - start).days < (lookback or MIN_HISTORY_DAYS):
                continue
            if pos < MIN_EACH_SIDE or len(included) - pos < MIN_EACH_SIDE:
                continue
            distance = abs(window - draft.window_days) + abs((lookback or 400) - (draft.lookback_days or 400))
            who = f"active in the last {lookback} days" if lookback else "all customers"
            options.append(
                (
                    distance,
                    Fix(
                        label=f"Use {window} days, {who}",
                        window_days=window,
                        lookback_days=lookback,
                        matches=len(included),
                        positives=pos,
                    ),
                )
            )
    options.sort(key=lambda item: item[0])
    return tuple(fix for _, fix in options[:3])
