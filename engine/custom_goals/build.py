"""The table a custom goal trains on: one row per included customer at the snapshot date.

Every signal is measured from events on or before the snapshot; the outcome comes only from the window after it, so
no column carries the answer. The columns are fixed (`FEATURES`), which is what lets the goal file declare them in
advance and the usual campaign run train on the table unchanged.
"""

from __future__ import annotations

from typing import Final

import numpy as np
import pandas as pd

from engine.custom_goals.draft import GoalDraft
from engine.custom_goals.ground import Events, _numbers

TARGET: Final[str] = "outcome"

#: (name, type, description) of every signal, in the table's order. Value columns are dropped when the file has none.
FEATURES: Final[tuple[tuple[str, str, str], ...]] = (
    ("orders_total", "integer", "Orders on or before the snapshot"),
    ("orders_30d", "integer", "Orders in the 30 days up to the snapshot"),
    ("orders_90d", "integer", "Orders in the 90 days up to the snapshot"),
    ("orders_180d", "integer", "Orders in the 180 days up to the snapshot"),
    ("days_since_last", "integer", "Days from the last order to the snapshot"),
    ("tenure_days", "integer", "Days from the first order to the snapshot"),
    ("active_months", "integer", "Calendar months with at least one order"),
    ("days_between_orders_mean", "float", "Mean days between consecutive orders; 0 with a single order"),
    ("spend_total", "float", "Total order value on or before the snapshot"),
    ("spend_90d", "float", "Order value in the 90 days up to the snapshot"),
    ("order_value_mean", "float", "Mean value of an order"),
)
VALUE_FEATURES: Final[frozenset[str]] = frozenset({"spend_total", "spend_90d", "order_value_mean"})


def build_table(events: Events, draft: GoalDraft) -> pd.DataFrame:
    """customer_id, snapshot_date, the signals and the outcome, one row per included customer."""
    frame = events.frame
    end = frame["day"].max()
    snapshot, included, outcome = _numbers(frame, end, draft)
    before = frame[(frame["day"] <= snapshot) & frame["entity"].isin(included)].copy()
    before["age"] = (snapshot - before["day"]).dt.days
    grouped = before.groupby("entity")
    table = pd.DataFrame(index=included)
    table["orders_total"] = grouped.size()
    for days in (30, 90, 180):
        table[f"orders_{days}d"] = before[before["age"] < days].groupby("entity").size()
    table["days_since_last"] = grouped["age"].min()
    table["tenure_days"] = grouped["age"].max()
    table["active_months"] = grouped["day"].apply(lambda d: d.dt.to_period("M").nunique())
    gaps = before.sort_values("day").groupby("entity")["day"].apply(lambda d: d.diff().dt.days.mean())
    table["days_between_orders_mean"] = gaps.fillna(0.0)
    has_value = "value" in before and before["value"].notna().any()
    if has_value:
        table["spend_total"] = grouped["value"].sum()
        table["spend_90d"] = before[before["age"] < 90].groupby("entity")["value"].sum()
        table["order_value_mean"] = grouped["value"].mean()
    table = table.fillna(0)
    for name, kind, _ in FEATURES:
        if name in table:
            table[name] = (
                table[name].astype("int64") if kind == "integer" else table[name].astype(float).round(2)
            )
    table[TARGET] = outcome.reindex(table.index).astype(int)
    table.index.name = "customer_id"
    table = table.reset_index()
    table.insert(1, "snapshot_date", snapshot.date().isoformat())
    return table.replace([np.inf, -np.inf], 0)


def feature_columns(table: pd.DataFrame) -> tuple[tuple[str, str, str], ...]:
    """The signals this table actually has (no value columns when the file has no amounts)."""
    return tuple(feature for feature in FEATURES if feature[0] in table.columns)
