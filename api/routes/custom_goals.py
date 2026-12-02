"""Custom goals (v1 prototype): draft a goal from the person's words, check it against their file, approve it.

* `POST /goal-drafts` - pass 1: the words become a draft, and ready-made goals that already fit are offered first.
* `POST /goal-drafts/ground` - pass 2: the draft (with any edit from the review card) on one of the client's files:
  the columns it reads, how many customers match, how often the outcome happened, the checks and their fixes.
* `POST /custom-goals` - the person approves the sentence: the numbers are worked out again here (never taken from
  the browser), the per-customer table is built and stored as a new upload, and the goal is saved as a goal file.
  The browser then starts the usual campaign run on that upload, so training is the same as for every other goal.
* `GET /custom-goals` - the client's approved custom goals.

Nothing here trains, contacts or decides on its own, and nothing sends a customer's rows anywhere: drafting is rules,
grounding is code, and approval is the person's, recorded with the exact sentence.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Final, Literal

import pandas as pd
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from api.access import set_audit_context
from api.access_policy import RoutePolicy, register
from api.deps import ConfigRootDep, StorageDep
from api.routes.uploads import finish_upload, http_error, load_upload, source_filename
from api.schemas import ErrorResponse, UploadResponse
from engine.access.roles import Principal, Role
from engine.config import RunMode, StrictBase, list_use_case_ids, load_use_case
from engine.custom_goals import store
from engine.custom_goals.build import build_table, feature_columns
from engine.custom_goals.draft import (
    LOOKBACKS,
    WINDOWS,
    GoalDraft,
    GoalMatch,
    draft_goal,
    match_ready_made,
    redraft,
)
from engine.custom_goals.ground import Columns, Events, GroundError, Grounding, ground, read_events
from engine.doctor.goal_names import GOAL_DISPLAY_NAMES
from engine.intake.config import load_intake_config
from engine.storage import Storage, StorageError, upload_key
from engine.utils.ids import new_upload_id

router: APIRouter = APIRouter(tags=["custom goals"])

register(
    {
        ("POST", "/goal-drafts"): RoutePolicy(
            role=Role.ANALYST, action="custom_goals.draft", purpose="draft a goal"
        ),
        ("POST", "/goal-drafts/ground"): RoutePolicy(
            role=Role.ANALYST, action="custom_goals.ground", purpose="check a goal against your data"
        ),
        ("POST", "/custom-goals"): RoutePolicy(
            role=Role.ANALYST,
            action="custom_goals.approve",
            object_type="use_case",
            purpose="approve a custom goal",
        ),
        ("GET", "/custom-goals"): RoutePolicy(
            role=Role.VIEWER, action="custom_goals.list", purpose="see custom goals"
        ),
    }
)

_ERRORS: Final[dict[int | str, dict[str, object]]] = {
    404: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}

#: Ready-made goals never offered as a match: the ones that contact no customer, and the document assistant.
_NOT_OFFERED: Final[frozenset[str]] = frozenset(
    {"order-fulfillment", "fault-prediction", "ai-onboarding-assistant", "rca"}
)


class DraftRequest(StrictBase):
    text: str = Field(min_length=3, max_length=400)


class DraftResponse(StrictBase):
    draft: GoalDraft
    matches: tuple[GoalMatch, ...]
    windows: tuple[int, ...] = WINDOWS
    lookbacks: tuple[int, ...] = LOOKBACKS


class GroundRequest(StrictBase):
    draft: GoalDraft
    upload_id: str = Field(pattern=r"^u_[0-9a-f]{6,32}$")
    window_days: int | None = None
    lookback_days: int | Literal["keep"] | None = "keep"


class ApproveRequest(StrictBase):
    draft: GoalDraft
    upload_id: str = Field(pattern=r"^u_[0-9a-f]{6,32}$")
    sentence: str = Field(
        description="The sentence the person read and approved; refused if it is not this draft's."
    )
    actions: store.Actions
    stage: Literal["Acquisition", "Growth", "Retain"] = "Retain"


class ApproveResponse(StrictBase):
    goal: store.CustomGoalRecord
    upload: UploadResponse


class CustomGoalList(StrictBase):
    goals: tuple[store.CustomGoalRecord, ...]


def _ready_made(root: Path) -> list[tuple[str, str, str]]:
    goals = []
    for goal_id in list_use_case_ids(root):
        if goal_id in _NOT_OFFERED:
            continue
        try:
            config = load_use_case(goal_id, root)
        except Exception:
            continue
        goals.append(
            (goal_id, GOAL_DISPLAY_NAMES.get(goal_id, config.name), f"{config.name} {config.description}")
        )
    return goals


def _events(storage: Storage, upload_id: str) -> tuple[Events, Columns]:
    load_upload(storage, upload_id)  # 404 for an unknown upload
    for name in (source_filename("csv"), source_filename("parquet")):
        key = upload_key(upload_id, name)
        if storage.exists(key):
            break
    else:
        raise http_error(404, "UPLOAD_NOT_FOUND", "That file is no longer stored.")
    try:
        with storage.open_read(key) as handle:
            data = handle.read()
        if key.endswith(".parquet"):
            frame = pd.read_parquet(io.BytesIO(data)).astype(str)
            buffer: object = io.StringIO(frame.to_csv(index=False))
        else:
            buffer = io.BytesIO(data)
        return read_events(buffer)
    except GroundError as exc:
        raise http_error(422, exc.code, exc.message) from exc
    except StorageError as exc:
        raise http_error(404, "UPLOAD_NOT_FOUND", "That file is no longer stored.") from exc


@router.post("/goal-drafts", response_model=DraftResponse, summary="Draft a goal from the person's words")
def create_draft(body: DraftRequest, root: ConfigRootDep) -> DraftResponse:
    """Pass 1. Rules, not an AI: the same words always give the same draft."""
    return DraftResponse(draft=draft_goal(body.text), matches=match_ready_made(body.text, _ready_made(root)))


@router.post(
    "/goal-drafts/ground", response_model=Grounding, responses=_ERRORS, summary="Check a goal against a file"
)
async def ground_draft(body: GroundRequest, storage: StorageDep) -> Grounding:
    """Pass 2: the draft (with the review card's edit, if any) on one of the client's files."""
    draft = redraft(body.draft, window_days=body.window_days, lookback_days=body.lookback_days)
    events, columns = await run_in_threadpool(_events, storage, body.upload_id)
    return await run_in_threadpool(ground, events, columns, draft)


@router.post(
    "/custom-goals",
    response_model=ApproveResponse,
    status_code=201,
    responses=_ERRORS,
    summary="Approve a custom goal",
)
async def approve_goal(
    body: ApproveRequest, request: Request, storage: StorageDep, root: ConfigRootDep
) -> ApproveResponse:
    """The person approves one sentence. Everything it rests on is worked out again here, from the file."""
    draft = redraft(body.draft, window_days=body.draft.window_days, lookback_days=body.draft.lookback_days)
    if body.sentence.strip() != draft.sentence:
        raise http_error(
            422,
            "SENTENCE_CHANGED",
            "What would be approved has changed; read the new sentence and approve again.",
        )
    events, columns = await run_in_threadpool(_events, storage, body.upload_id)
    grounding = await run_in_threadpool(ground, events, columns, draft)
    if not grounding.ready:
        failed = "; ".join(c.message for c in grounding.checks if not c.ok)
        raise http_error(422, "GOAL_NOT_READY", f"This goal cannot be trained on this file yet: {failed}")
    table = await run_in_threadpool(build_table, events, draft)
    source = load_upload(storage, body.upload_id)
    principal = getattr(request.state, "principal", None)
    approver = principal.username if isinstance(principal, Principal) else "local operator"
    goal_id = store.new_goal_id(draft.name)
    examples = {c: [str(v) for v in table[c].head(5)] for c in table.columns if c != "customer_id"}
    document = store.goal_document(
        goal_id, draft, body.actions, body.stage, feature_columns(table), examples, source.file_name
    )
    record = store.CustomGoalRecord(
        id=goal_id,
        name=draft.name,
        sentence=draft.sentence,
        stage=body.stage,
        draft=draft,
        actions=body.actions,
        approved_by=approver,
        approved_at=store.now_iso(),
        source_upload_id=body.upload_id,
        snapshot_date=grounding.snapshot_date,
        matches=grounding.matches,
        positives=grounding.positives,
    )
    try:
        store.save_goal(document, record)
    except store.StoreError as exc:
        raise http_error(422, exc.code, exc.message) from exc
    # the table the goal trains on, stored as an ordinary upload of the new goal
    upload_id = new_upload_id()
    csv = table.to_csv(index=False).encode("utf-8")
    key = upload_key(upload_id, source_filename("csv"))
    storage.write_bytes(key, csv)
    upload = await run_in_threadpool(
        finish_upload,
        storage,
        load_use_case(goal_id, root),
        upload_id=upload_id,
        source_key=key,
        file_format="csv",
        file_name=f"{source.file_name} (custom goal table)",
        file_size_bytes=len(csv),
        mode=RunMode.TRAIN,
        intake=load_intake_config(root),
        intake_enabled=False,
    )
    record = store.update_record(goal_id, prepared_upload_id=upload_id)
    set_audit_context(request, details={"use_case_id": goal_id})
    return ApproveResponse(goal=record, upload=upload)


@router.get("/custom-goals", response_model=CustomGoalList, summary="The client's approved custom goals")
def list_custom_goals() -> CustomGoalList:
    return CustomGoalList(goals=store.list_goals())
