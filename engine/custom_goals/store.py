"""An approved custom goal, saved as an ordinary goal file the engine loads by its id.

The file is written from a fixed template (only the draft's checked fields and the person's action words change), into
`<data_dir>/custom_goals/` beside a record of who approved which sentence, when, and from which file. It is checked
by the engine's own validator (`load_use_case`) before it is kept: a file the engine would refuse is never left behind.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime
from typing import Any, Final

import yaml
from pydantic import Field

from engine.config import (
    CUSTOM_GOAL_PREFIX,
    ConfigError,
    StrictBase,
    custom_goal_path,
    custom_goals_dir,
    load_use_case,
)
from engine.custom_goals.build import TARGET
from engine.custom_goals.draft import GoalDraft

#: The three groups a goal's contact list is split into, by the model's score.
BANDS: Final[tuple[tuple[str, float], ...]] = (("High", 0.8), ("Medium", 0.5), ("Low", 0.0))
DEFAULT_ACTIONS: Final[dict[str, str]] = {
    "happens": "Encourage it: best offer",
    "does_not_happen": "Win them back now: retention offer",
}
STAGES: Final[tuple[str, ...]] = ("Acquisition", "Growth", "Retain")


class Actions(StrictBase):
    high: str = Field(min_length=1, max_length=80)
    medium: str = Field(min_length=1, max_length=80)
    low: str = Field(min_length=1, max_length=80)


class CustomGoalRecord(StrictBase):
    """Who approved what: kept beside the goal file."""

    id: str
    name: str
    sentence: str
    stage: str
    draft: GoalDraft
    actions: Actions
    approved_by: str
    approved_at: str
    source_upload_id: str
    prepared_upload_id: str | None = None
    snapshot_date: str
    matches: int
    positives: int


class StoreError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def default_actions(draft: GoalDraft) -> Actions:
    return Actions(high=DEFAULT_ACTIONS[draft.outcome], medium="Reminder e-mail", low="No action")


def new_goal_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "goal"
    return f"{CUSTOM_GOAL_PREFIX}{slug}-{secrets.token_hex(2)}"


def goal_document(
    goal_id: str,
    draft: GoalDraft,
    actions: Actions,
    stage: str,
    features: tuple[tuple[str, str, str], ...],
    examples: dict[str, list[str]],
    source_name: str,
) -> dict[str, Any]:
    """The goal file: the retail win-back template's shape, with this goal's outcome, signals and actions."""
    did = "did it" if draft.outcome == "happens" else "did not do it"
    columns: list[dict[str, Any]] = [
        {
            "name": "customer_id",
            "role": "primary_key",
            "type": "string",
            "description": "Unique customer identifier. Never used as a feature.",
            "examples": ["C-0001", "C-0002", "C-0003", "C-0004", "C-0005"],
        },
        {
            "name": "snapshot_date",
            "role": "time",
            "type": "date",
            "description": "Date the signals describe the customer as of. Nothing after it is used.",
            "examples": examples.get("snapshot_date", ["2026-01-01"] * 5),
        },
        *[
            {
                "name": name,
                "role": "feature",
                "type": kind,
                "description": description,
                "examples": examples.get(name, ["0"] * 5),
            }
            for name, kind, description in features
        ],
        {
            "name": TARGET,
            "role": "target",
            "type": "integer",
            "description": f"Target: 1 when the customer {did} in the {draft.window_days} days after the snapshot. Leave blank when scoring.",
            "examples": examples.get(TARGET, ["0", "1", "0", "1", "0"]),
        },
    ]
    return {
        "id": goal_id,
        "name": draft.name,
        "description": draft.sentence,
        "lifecycle_stage": stage,
        "entity": "customer",
        "target": {
            "column": TARGET,
            "positive_label": 1,
            "definition": draft.sentence,
            "label_source": f"Built by Campaign Manager.ai from {source_name}, approved as a custom goal",
        },
        "primary_key_hints": ["customer_id"],
        "model_search": {"metric": "pr_auc"},
        "actions": {
            "score_field": "goal_prob",
            "bands": [
                {"name": band, "min_score": cut, "action": text}
                for (band, cut), text in zip(BANDS, (actions.high, actions.medium, actions.low), strict=True)
            ],
            "suppression": {"opt_out_column": None, "recently_contacted_column": None},
        },
        "output": {
            "kpi": {"label": "Customers to act on", "formula": 'count_where_band_in(["High","Medium"])'}
        },
        "ui": {
            "pages": {"data": "Order history at the snapshot", "model": draft.name, "output": "Contact list"}
        },
        "template": {"columns": columns},
        "agent": {
            "goal": draft.sentence,
            "knowledge": [
                f"The outcome is read in the {draft.window_days} days after the snapshot.",
                "Every signal is measured on or before the snapshot.",
            ],
            "column_hints": {"target_synonyms": [TARGET]},
            "levels": ["clean"],
        },
    }


def save_goal(document: dict[str, Any], record: CustomGoalRecord) -> None:
    """Write the goal file and its record, then load it as the engine would; remove both if it is refused."""
    folder = custom_goals_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = custom_goal_path(record.id)
    path.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True), encoding="utf-8")
    record_path = path.with_suffix(".json")
    record_path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    try:
        load_use_case(record.id)
    except ConfigError as exc:
        path.unlink(missing_ok=True)
        record_path.unlink(missing_ok=True)
        raise StoreError("GOAL_REFUSED", f"The goal could not be saved: {exc}") from exc


def update_record(goal_id: str, **changes: Any) -> CustomGoalRecord:
    path = custom_goal_path(goal_id).with_suffix(".json")
    record = CustomGoalRecord.model_validate_json(path.read_text(encoding="utf-8"))
    updated = record.model_copy(update=changes)
    path.write_text(updated.model_dump_json(indent=2), encoding="utf-8")
    return updated


def list_goals() -> tuple[CustomGoalRecord, ...]:
    """Every approved custom goal, newest first."""
    folder = custom_goals_dir()
    if not folder.is_dir():
        return ()
    records = []
    for path in folder.glob("*.json"):
        try:
            records.append(CustomGoalRecord.model_validate(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return tuple(sorted(records, key=lambda r: r.approved_at, reverse=True))


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
