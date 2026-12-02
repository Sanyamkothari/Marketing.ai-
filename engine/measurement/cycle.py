"""The monthly loop after scoring: the treat list, the measurement and the learning, for a schedule (Plan J M107).

The value has to arrive every month without someone downloading and uploading files. A scoring schedule
already rebuilds the recipe on the client's newest tables and scores with the model in use
(`engine.scheduling.firing`); three more schedule kinds carry the cycle on, each reading only what the
step before it wrote, so each can run on its own cadence and a missed day simply waits for the next:

* **treat_list** (`treat_list_step`) - the newest finished scoring run of the use case and client that has
  no campaign yet gets its treat list (`engine.decide.treat_list.ensure_treat_list`, M98) and its campaign
  record (`open_campaign`, what `POST /campaigns` does). The list stays a download: nothing is sent.
* **measure** (`measure_step`) - once the newest live campaign's outcome window has closed, its outcomes
  are read from a saved connection for exactly that window (`engine.measurement.pull`, read-only, one
  quoted date-window `WHERE` for a SQL database), kept as an ordinary upload with `pull_source.json` beside
  it, given to the campaign (`record_outcomes`, what `POST /campaigns/{id}/outcomes` does) and measured
  through the one measurement path against its test plan (`measure_recorded`, what
  `POST /campaigns/{id}/measure` does). Plan K M138: with the harm alarm on, a campaign whose window is still
  open is read so far in memory (`interim_reading`) and checked for harm, nothing else stored.
* **learn** (`learn_step`) - the newest measured campaign that was not learned from yet teaches the next
  model (`learn_from_campaign`): the frame M106 builds from the cycle's randomised rows
  (`engine.measurement.learn`), trained as an uplift run whose challenger always waits for an Approver.
  Nothing here promotes or approves anything.

`open_campaign`, `record_outcomes` and `measure_recorded` are the engine halves of the three campaign
routes (`api/routes/campaigns.py`), which call them, so a schedule and a person measure a campaign through
the same code. Errors are `CycleError`, with the code, status and message the route answers with.

**Codes.** `CYCLE_SERVICES_MISSING`: a deployment that gives the scheduler no campaign store or no
connections cannot run these kinds. `LEARN_NOT_READY`: the measured campaign cannot teach a model yet (too
few customers or responders in a group, or an amount rather than a yes/no outcome). Both are in
`CYCLE_CODES`, joined into `PLAN_J_CODES` at integration.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, Literal

from pydantic import AwareDatetime, Field

from engine.config import RunMode, StrictBase, UseCaseConfig
from engine.contracts import Artefact, DatasetProfile, RunRecord, RunState
from engine.doctor.goal_names import goal_display_name
from engine.measurement.campaign import (
    ASSIGNMENT_FILENAME,
    CAMPAIGN_FILENAME,
    CAMPAIGN_OUTCOMES_MISSING,
    CONTACT_FILENAME,
    CONTACT_READOUT_FILENAME,
    INTENDED_COLUMN,
    OUTCOMES_FILENAME,
    REPORT_FILENAME,
    TEST_PLAN_FILENAME,
    Campaign,
    CampaignKind,
    CampaignOutcomes,
    CampaignStatus,
    CampaignStore,
    assignment_counts,
    build_assignment,
    campaign_key,
    chosen_intended_keys,
    epoch_mismatch,
    holdout_identity,
    new_campaign_id,
    read_frame,
    save_campaign,
    write_frame,
)
from engine.storage import Storage, StorageError, run_key, upload_key
from engine.utils.logging import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    import pandas as pd
    from sqlalchemy.engine import Engine

    from engine.access.roles import Principal
    from engine.connections.store import ConnectionStore
    from engine.jobs import JobRunner
    from engine.measurement.audit import AuditReadout
    from engine.measurement.harm import HarmAlarmSettings, HarmOutcome
    from engine.measurement.pull import OutcomePullSpec
    from engine.measurement.reconcile import ContactReadout, UnlistedRule
    from engine.measurement.segments import SegmentEffects
    from engine.registry import ModelRegistry
    from engine.uplift.contracts import IncrementalityReport

__all__ = [
    "CYCLE_CODES",
    "CYCLE_SERVICES_MISSING",
    "LEARNED_FILENAME",
    "LEARN_NOT_READY",
    "LEARN_REFUSED_FILENAME",
    "CampaignLearnRefused",
    "CampaignLearned",
    "CycleError",
    "CycleServices",
    "Measured",
    "StepOutcome",
    "StoredUpload",
    "contact_readout",
    "covariate_date_column",
    "default_outcome_window",
    "epoch_refusal",
    "learn_from_campaign",
    "learn_step",
    "measure_recorded",
    "measure_step",
    "offer_arguments",
    "open_campaign",
    "record_outcomes",
    "refresh_contacts",
    "segment_effects",
    "store_frame_upload",
    "target_of",
    "treat_list_step",
]

_LOGGER = get_logger(__name__)

CYCLE_SERVICES_MISSING: Final[str] = "CYCLE_SERVICES_MISSING"
LEARN_NOT_READY: Final[str] = "LEARN_NOT_READY"
CYCLE_CODES: Final[frozenset[str]] = frozenset({CYCLE_SERVICES_MISSING, LEARN_NOT_READY})

MEASURE_NOT_OFFERED: Final[str] = "MEASURE_NOT_OFFERED"
"""`api.routes.measure.MEASURE_NOT_OFFERED`: the use case contacts nobody or holds nobody back."""
MEASURE_INVALID: Final[str] = "MEASURE_INVALID"
"""`api.routes.measure.MEASURE_INVALID`: the run's files cannot be turned into an experiment."""
RUN_NOT_SCORED: Final[str] = "RUN_NOT_SCORED"
CAMPAIGN_INVALID: Final[str] = "CAMPAIGN_INVALID"
"""`api.routes.campaigns.CAMPAIGN_INVALID` (M94)."""

LEARNED_FILENAME: Final[str] = "learned.json"
"""`campaigns/<id>/learned.json`: which uplift run a scheduled learn started from the campaign. Ids only."""
LEARN_REFUSED_FILENAME: Final[str] = "learn_refused.json"
"""`campaigns/<id>/learn_refused.json`: a scheduled learn was refused for the campaign (its code only)."""

UPLOAD_RECORD_FILENAME: Final[str] = "upload.json"
UPLOAD_PROFILE_FILENAME: Final[str] = "profile.json"
UPLOAD_FINGERPRINT_FILENAME: Final[str] = "fingerprint.json"
UPLOAD_VALIDATION_FILENAME: Final[str] = "validation.json"
"""The names `api.routes.uploads` gives an upload's files (`tests/unit/measurement/test_cycle_upload.py`)."""


class CycleError(Exception):
    """A loop step or a campaign route refused. `status` and `path` are what the route answers with."""

    def __init__(self, code: str, message: str, *, status: int = 409, path: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.path = path


@dataclass(frozen=True)
class CycleServices:
    """What the loop's kinds need beyond a firing's own services (`FiringServices.cycle`).

    `campaigns` is the platform database's campaign store; `connections` the saved connections, for the
    sources and outcomes read from them (None: nothing is read from a connection); `ledger_engine` the
    platform database, for the persistent holdout's epochs (None: the epoch check reads no ledger).
    """

    campaigns: CampaignStore
    connections: ConnectionStore | None = None
    ledger_engine: Engine | None = None


@dataclass(frozen=True)
class StepOutcome:
    """What one loop step did: its result code, the run it read or started, and the alert to raise."""

    result_code: str
    run_id: str | None = None
    running: bool = False
    """True when `run_id` is a run this step started, which the firing waits for."""
    campaign_id: str | None = None
    alert: str | None = None
    """A sentence for a person when the step produced something to act on; None for a quiet step."""
    harms: tuple[HarmOutcome, ...] = ()
    """PLAN-K (M138, DEC-1403): the harm checks of this step's interim readings; their new alarms are alerted."""


class CampaignLearned(StrictBase):
    """`campaigns/<id>/learned.json`: the model a scheduled learn started from this campaign."""

    campaign_id: str
    run_id: str = Field(description="The scoring run whose campaign was learned from.")
    uplift_run_id: str = Field(description="The training run started on the campaign's randomised rows.")
    learned_at: AwareDatetime


class CampaignLearnRefused(StrictBase):
    """`campaigns/<id>/learn_refused.json`: a scheduled learn was refused for this campaign, and why (a code).

    The refusal depends on the campaign's own files and on its measurement, so while the campaign keeps the
    measurement that was judged the next firing does not try again and raise the same failure alert every
    day: it answers `LEARN_REFUSED` quietly. Once a person measures the campaign again
    (`POST /campaigns/{id}/measure`), its `measured_at` changes and the next firing tries again, overwriting
    this marker if it is refused again.
    """

    campaign_id: str
    code: str = Field(description="The refusal's code, e.g. LEARN_NO_OVERLAP.")
    refused_at: AwareDatetime
    measured_at: AwareDatetime | None = Field(
        default=None, description="The campaign's `measured_at` when it was refused: the measurement judged."
    )


# ---------------------------------------------------------------------------
# An upload written by the engine
# ---------------------------------------------------------------------------
class _UploadDocument(Artefact):
    """`upload.json`, field for field `api.schemas.UploadRecord`, which the engine may not import (DEC-327).

    `tests/unit/measurement/test_cycle_upload.py` keeps the two identical and reads this document back as
    an `UploadRecord`.
    """

    upload_id: str
    use_case_id: str
    mode: RunMode
    file_name: str
    file_format: Literal["csv", "parquet"]
    file_size_bytes: int
    delimiter: str | None
    encoding: str
    row_count: int
    column_count: int
    source_key: str
    profile_key: str
    fingerprint_key: str
    fingerprint_hash: str
    created_at: AwareDatetime
    synthetic: bool = False
    original_key: str | None = None  # Plan L M150 (DEC-1501): `UploadRecord` gained these two
    intake_key: str | None = None


@dataclass(frozen=True)
class StoredUpload:
    """An upload the engine wrote: what `engine.runs.UploadInfo` needs, and its profile."""

    upload_id: str
    file_name: str
    source_key: str
    profile: DatasetProfile
    file_format: Literal["csv", "parquet"] = "parquet"


def store_frame_upload(
    storage: Storage,
    config: UseCaseConfig,
    frame: pd.DataFrame,
    *,
    file_name: str,
    mode: RunMode,
    now: datetime,
    synthetic: bool = False,
) -> StoredUpload:
    """Store `frame` as an ordinary upload, profiled exactly as `POST /uploads` profiles a file.

    The engine half of `api.routes.measure._write_upload`: a pulled outcomes table and a learned experiment
    are uploads in every respect, so the privacy jobs, the Data page and a run read them as any other.
    """
    from engine.stages import ingest
    from engine.utils.ids import new_upload_id

    upload_id = new_upload_id()
    source_key = upload_key(upload_id, "source.parquet")
    with storage.open_write(source_key) as sink:
        frame.to_parquet(sink, index=False)
    read = ingest.read_upload(
        storage, source_key, file_format="parquet", row_cap=ingest.profile_row_cap(config)
    )
    profile = ingest.profile_dataset(
        read.frame,
        config,
        upload_id=upload_id,
        file_name=file_name,
        file_format="parquet",
        file_size_bytes=storage.size_bytes(source_key),
        delimiter=None,
        encoding=read.encoding,
        row_count=read.row_count,
        fingerprint=read.fingerprint,
    )
    document = _UploadDocument(
        upload_id=upload_id,
        use_case_id=config.id,
        mode=mode,
        file_name=profile.file_name,
        file_format="parquet",
        file_size_bytes=profile.file_size_bytes,
        delimiter=None,
        encoding=profile.encoding,
        row_count=profile.row_count,
        column_count=profile.column_count,
        source_key=source_key,
        profile_key=upload_key(upload_id, UPLOAD_PROFILE_FILENAME),
        fingerprint_key=upload_key(upload_id, UPLOAD_FINGERPRINT_FILENAME),
        fingerprint_hash=profile.fingerprint.hash,
        created_at=now,
        synthetic=synthetic,
    )
    storage.write_model(document.profile_key, profile)
    storage.write_model(document.fingerprint_key, profile.fingerprint)
    storage.write_model(upload_key(upload_id, UPLOAD_RECORD_FILENAME), document)
    return StoredUpload(
        upload_id=upload_id, file_name=profile.file_name, source_key=source_key, profile=profile
    )


# ---------------------------------------------------------------------------
# The campaign routes' engine halves
# ---------------------------------------------------------------------------
def default_outcome_window(config: UseCaseConfig) -> int | None:
    """The use case's outcome window, as `POST /campaigns` reads it when none is given."""
    return config.uplift.outcome_window_days or (
        config.label.horizon_days if config.label is not None else None
    )


def target_of(config: UseCaseConfig | None) -> str:
    """The use case's outcome column, as step 4 names it (`api.routes.measure._target`)."""
    return (config.target.column if config is not None else None) or "outcome"


def _goal_name(config: UseCaseConfig) -> str:
    """The goal as the screens name it, so a campaign's name and its notices say what the person clicked
    ("Bring back shoppers who stopped buying, 1 Dec 2026", not "Retail Win-back, 1 Dec 2026")."""
    return goal_display_name(config.id, config.name)


def _unused_default_name(store: CampaignStore, config: UseCaseConfig, start: datetime) -> str:
    """The default campaign name ("Goal, 16 Oct 2026"), with " (2)", " (3)" ... when that day's name is taken.

    Only the name given to a new campaign changes; the names already stored are never rewritten.
    """
    base = f"{_goal_name(config)}, {start.day} {start:%b %Y}"
    taken = {c.name for c in store.list(use_case_id=config.id, limit=None)}
    if base not in taken:
        return base
    number = 2
    while f"{base} ({number})" in taken:
        number += 1
    return f"{base} ({number})"


def open_campaign(
    storage: Storage,
    store: CampaignStore,
    record: RunRecord,
    config: UseCaseConfig,
    *,
    finished_at: datetime,
    treatment_start: datetime | None,
    bands: tuple[str, ...] | None,
    outcome_window_days: int | None,
    name: str | None,
    created_by: str,
    now: datetime,
) -> Campaign:
    """Record the campaign a finished scoring run's list went out as (`POST /campaigns`, DEC-1304 (a), (b)).

    `finished_at` is the run's finish time, checked by the caller. The assignment is written before the
    record and removed again when the record cannot be saved.
    """
    import pandas as pd

    from engine.decide.variant_arms import variant_arms_not_sent, variant_campaign_scope, with_variant_arms
    from engine.holdout.assign import run_holdout_spec
    from engine.stages import export
    from engine.uplift.measure import measure_offered

    if not measure_offered(config):
        raise CycleError(
            MEASURE_NOT_OFFERED,
            f"{_goal_name(config)} holds nobody back or contacts nobody, so it has no campaign.",
        )
    if treatment_start is not None and treatment_start < finished_at:
        raise CycleError(
            CAMPAIGN_INVALID,
            "A campaign cannot go out before its list was made: give a treatment start on or after the run finished.",
            status=422,
            path="treatment_start",
        )
    try:
        scores = pd.read_parquet(
            io.BytesIO(storage.read_bytes(run_key(record.run_id, export.SCORES_PARQUET)))
        )
    except StorageError as exc:
        raise CycleError(RUN_NOT_SCORED, "This run has no scores file to build a campaign from.") from exc
    holdout_table = holdout_table_of(storage, record.run_id)
    # A run that chose the offer per customer is measured within the customers its policy meant to contact
    # (DEC-1311 (ai)), not within the first offer's `intended_treatment`.
    intended_keys = (
        chosen_intended_keys(storage, record.run_id) if "intended_treatment" in scores.columns else None
    )
    # Plan K M140 (DEC-1407): a run whose message arms are in force is measured within the groups its copy was
    # written for, and each contacted customer's arm is kept. None for every other run, which is unchanged.
    variants = variant_campaign_scope(storage, record.run_id, record.primary_key, use_case=config)
    # Plan K M145 (DEC-1412): an arm the compliance gate stopped by its words (or sent to nobody) is set aside
    # whole - its customers in neither campaign arm, as `scope_keys` cuts any customer - so no message that was
    # not sent as drawn is measured. Empty without the gate or the arms: nothing changes.
    set_aside = {} if variants is None else variant_arms_not_sent(storage, record.run_id)
    if variants is not None and set_aside:
        keep = ~variants[1].isin(list(set_aside)).to_numpy(dtype=bool)
        variants = (variants[0][keep], variants[1][keep])
    try:
        assignment = build_assignment(
            scores,
            primary_key=record.primary_key,
            bands=bands,
            holdout=holdout_table,
            intended_keys=intended_keys,
            scope_keys=None if variants is None else variants[0],
        )
    except ValueError as exc:
        raise CycleError(CAMPAIGN_INVALID, str(exc), status=422, path="bands" if bands else None) from exc
    if variants is not None:
        assignment = with_variant_arms(assignment, variants[1], record.primary_key)
    counts = assignment_counts(assignment)
    holdout_scope, holdout_key, holdout_epoch = holdout_identity(run_holdout_spec(storage, record.run_id))
    uplift_run = "intended_treatment" in scores.columns
    start = treatment_start or finished_at
    # The default name says no "sent": the list is a draft until it is downloaded.
    campaign = Campaign(
        campaign_id=new_campaign_id(now),
        kind=CampaignKind.SCORED,
        name=name or _unused_default_name(store, config, start),
        use_case_id=record.use_case_id,
        run_ids=(record.run_id,),
        primary_key=record.primary_key,
        treatment_start=start,
        treatment_start_source="entered" if treatment_start is not None else "run_finished",
        outcome_window_days=outcome_window_days,
        population="intended" if uplift_run else ("bands" if bands is not None else "eligible"),
        bands=bands,
        causal=counts.holdout > 0,
        causal_basis="engine_random" if counts.holdout > 0 else "not_random",
        holdout_scope=holdout_scope,
        holdout_scope_key=holdout_key,
        holdout_epoch=holdout_epoch,
        counts=counts,
        intended_source=None if intended_keys is None else "offer_choice",
        status=CampaignStatus.LIVE,
        created_at=now,
        created_by=created_by,
        variant_arms_set_aside=set_aside or None,
    )
    assignment_key = campaign_key(campaign.campaign_id, ASSIGNMENT_FILENAME)
    write_frame(storage, assignment_key, assignment)
    try:
        save_campaign(store, storage, campaign, create=True)
    except Exception:
        # Without its record the privacy jobs cannot read the assignment's key or date: never leave one.
        _discard(storage, assignment_key, campaign_key(campaign.campaign_id, CAMPAIGN_FILENAME))
        raise
    return campaign


def holdout_table_of(storage: Storage, run_id: str) -> Any:
    """The run's `holdout_assignment.parquet` (M92), or None when the run wrote none (a default run).

    `scores.*` carries no explore flag (DEC-1302 (c)): the campaign's assignment takes `explore` and
    `explore_probability` from this file, joined on the key.
    """
    import pandas as pd

    from engine.holdout.assign import HOLDOUT_ASSIGNMENT_FILENAME

    key = run_key(run_id, HOLDOUT_ASSIGNMENT_FILENAME)
    try:
        return pd.read_parquet(io.BytesIO(storage.read_bytes(key))) if storage.exists(key) else None
    except StorageError:
        return None


def record_outcomes(
    storage: Storage,
    store: CampaignStore,
    campaign: Campaign,
    frame: pd.DataFrame,
    *,
    upload_id: str,
    file_name: str,
    config: UseCaseConfig | None,
    outcome_column: str | None,
    positive_label: str | None,
    treatment_date_column: str | None,
    covariate_column: str | None,
    covariate_date_column: str | None,
    now: datetime,
) -> Campaign:
    """Give `campaign` its outcomes (`POST /campaigns/{id}/outcomes`): the needed columns, copied and recorded."""
    outcome, wanted = outcome_columns(
        [str(name) for name in frame.columns],
        campaign,
        config=config,
        outcome_column=outcome_column,
        treatment_date_column=treatment_date_column,
        covariate_column=covariate_column,
        covariate_date_column=covariate_date_column,
    )
    kept = frame[wanted]
    try:
        write_frame(storage, campaign_key(campaign.campaign_id, OUTCOMES_FILENAME), kept)
    except (ValueError, TypeError) as exc:  # a column pyarrow cannot store as one type
        raise CycleError(
            CAMPAIGN_INVALID, "The outcomes file mixes kinds of value in one column.", status=422
        ) from exc
    updated = campaign.model_copy(
        update={
            "outcomes": CampaignOutcomes(
                upload_id=upload_id,
                file_name=file_name,
                outcome_column=outcome,
                outcome_named=outcome_column is not None,
                positive_label=positive_label,
                treatment_date_column=treatment_date_column,
                rows=len(kept.index),
                added_at=now,
                covariate_column=covariate_column,
                covariate_date_column=covariate_date_column if covariate_column is not None else None,
            )
        }
    )
    save_campaign(store, storage, updated)
    return updated


def outcome_columns(
    columns: list[str],
    campaign: Campaign,
    *,
    config: UseCaseConfig | None,
    outcome_column: str | None,
    treatment_date_column: str | None,
    covariate_column: str | None,
    covariate_date_column: str | None,
) -> tuple[str, list[str]]:
    """`(outcome column, the columns kept)` of an outcomes table with `columns`; `CycleError` when one is missing.

    `record_outcomes`' own check, run on its own by the scheduled measure step before anything is stored.
    """
    from engine.config import key_columns
    from engine.measurement.continuous import COVARIATE_NOT_BEFORE_CAMPAIGN
    from engine.uplift.measure import detect_outcome_column

    try:
        outcome = outcome_column or detect_outcome_column(
            columns,
            primary_key=campaign.primary_key,
            target_column=target_of(config),
            label_name=config.label.name if config is not None and config.label is not None else None,
        )
    except ValueError as exc:
        raise CycleError(CAMPAIGN_INVALID, str(exc), status=422, path="upload_id") from exc
    wanted = [*key_columns(campaign.primary_key), outcome]
    if treatment_date_column is not None:
        wanted.append(treatment_date_column)
    if covariate_column is not None:  # Plan J M102: the adjustment needs to know when it was measured
        if covariate_date_column is None:
            raise CycleError(
                COVARIATE_NOT_BEFORE_CAMPAIGN,
                f"Name the column holding the date each {covariate_column!r} value was measured up to: "
                f"without it the value cannot be shown to come from before the campaign.",
                status=422,
                path="covariate_date_column",
            )
        wanted += [covariate_column, covariate_date_column]
    missing = [name for name in wanted if name not in columns]
    if missing:
        raise CycleError(
            CAMPAIGN_INVALID,
            f"The outcomes file has no column {', '.join(repr(m) for m in missing)}.",
            status=422,
        )
    return outcome, list(dict.fromkeys(wanted))


@dataclass(frozen=True)
class Measured:
    """`measure_recorded`'s answer: the report, and the campaign as stored (None when nothing was stored)."""

    report: IncrementalityReport
    campaign: Campaign | None
    matured: bool
    """False while some customer's outcome window is open: nothing was stored (CAMPAIGN_NOT_MATURED)."""


def measure_recorded(
    storage: Storage,
    store: CampaignStore,
    campaign: Campaign,
    *,
    as_of: datetime,
    outcome_window_days: int | None,
    covariate_column: str | None,
    outcome_kind: Literal["binary", "continuous"] | None,
    ledger_engine: Callable[[], Engine | None] | None,
    now: datetime,
    covariate_source: Literal["column", "run_score"] | None = None,
    config_root: Path | None = None,
) -> Measured:
    """Measure a campaign that has its outcomes through the one path, against its plan (`POST /campaigns/{id}/measure`).

    Raises `CycleError` with the route's codes: `CAMPAIGN_OUTCOMES_MISSING`, `CAMPAIGN_EPOCH_MISMATCH`,
    `TEST_PLAN_CHANGED`, `COVARIATE_NOT_BEFORE_CAMPAIGN`, `CAMPAIGN_INVALID`. A campaign some of whose
    outcome windows are still open stores nothing and answers `matured=False`. `now` stamps a recomputed
    contact readout; `as_of` is the moment the outcomes are read as of.

    `covariate_source` (Plan K M135): `run_score` adjusts by the scoring run's prediction. Null: the plan's
    (a `covariate_column` named alone means a column). The prediction is read from the campaign's scoring run
    only when the plan in force registered it; otherwise the measurement is refused as a change of plan.

    Plan K M136 (DEC-1402): once the report is stored, the Estimated figure of every comparable campaign of the use
    case is rewritten (`engine.measurement.pooling`) when `configs/measurement.yaml` under `config_root` turns
    pooling on; with it off (the default) nothing more is read or written.
    """
    from engine.decide.variant_arms import (
        VARIANT_ARM_COLUMN,
        VARIANT_COMPARISON_FILENAME,
        compare_variant_arms,
        variant_measure_arguments,
    )
    from engine.measurement.audit import AUDIT_FILENAME, AuditReadout, label_report
    from engine.measurement.campaign import CAMPAIGN_EPOCH_MISMATCH
    from engine.measurement.continuous import COVARIATE_NOT_BEFORE_CAMPAIGN, CovariateNotBeforeCampaignError
    from engine.measurement.measure import measure_campaign
    from engine.measurement.plan import TEST_PLAN_CHANGED, TestPlan, TestPlanChangedError
    from engine.measurement.pooling import load_pooling_settings, refresh_pooled_estimates  # PLAN-K (M136)
    from engine.measurement.programme import PROGRAMME_FILENAME, ProgrammeReadout
    from engine.measurement.segments import SEGMENT_EFFECTS_FILENAME
    from engine.uplift.contracts import IncrementalityStatus

    pooling = load_pooling_settings(config_root)  # PLAN-K (M136): read before anything is stored
    campaign_id = campaign.campaign_id
    if campaign.outcomes is None:
        raise CycleError(CAMPAIGN_OUTCOMES_MISSING, "Add the campaign's outcomes file first.")
    assignment = read_frame(storage, campaign_key(campaign_id, ASSIGNMENT_FILENAME))
    outcomes = read_frame(storage, campaign_key(campaign_id, OUTCOMES_FILENAME))
    plan = _stored(storage, campaign_key(campaign_id, TEST_PLAN_FILENAME), TestPlan)
    window = outcome_window_days if outcome_window_days is not None else campaign.outcome_window_days
    mismatch = epoch_refusal(storage, campaign, ledger_engine=ledger_engine, window=window, as_of=as_of)
    if mismatch is not None:
        raise CycleError(CAMPAIGN_EPOCH_MISMATCH, mismatch)
    # The pre-registered covariate is measured with unless another one is named: leaving it out of the
    # request is not a change of plan.
    source = covariate_source or ("column" if covariate_column is not None else None)
    if source is None and plan is not None:
        source = plan.covariate_source
    covariate = covariate_column
    if covariate is None and plan is not None and source != "run_score":
        covariate = plan.covariate_column
    # Plan J M102: the outcome is read as the plan registered it (a different kind named is a change of plan,
    # refused by `measure_campaign`), else as asked, else as yes/no. An audited or programme campaign that
    # measured an amount without a plan keeps its kind (M103).
    audit: AuditReadout | None = _stored(storage, campaign_key(campaign_id, AUDIT_FILENAME), AuditReadout)
    programme = _stored(storage, campaign_key(campaign_id, PROGRAMME_FILENAME), ProgrammeReadout)
    kind = (
        outcome_kind
        or (plan.outcome_kind if plan is not None else None)
        or (audit.outcome_kind if audit is not None else None)
        or (programme.outcome_kind if programme is not None else None)
        or "binary"
    )
    offers = {} if audit is None or not audit.offers else offer_arguments(audit)  # several offers (M103)
    # Message arms (Plan K M140, DEC-1407): compared on a yes/no outcome without a covariate (a column, or M135's
    # run prediction) only; otherwise the campaign is measured as a whole, as it was before the arms were drawn.
    adjusted_by = covariate if covariate is not None else ("run_score" if source == "run_score" else None)
    offers = offers or variant_measure_arguments(assignment, outcome_kind=kind, covariate=adjusted_by)
    try:
        prediction = None
        if source == "run_score" and plan is not None and plan.covariate_source == "run_score" and not offers:
            from engine.measurement.run_score import load_run_prediction

            prediction = load_run_prediction(storage, campaign)  # Plan K M135: the run's own prediction
        report = measure_campaign(
            assignment,
            outcomes,
            run_id=campaign.run_ids[0] if campaign.run_ids else campaign_id,
            primary_key=campaign.primary_key,
            outcome_column=campaign.outcomes.outcome_column,
            positive_label=campaign.outcomes.positive_label,
            intended_column=INTENDED_COLUMN,
            treatment_time=campaign.treatment_start,
            treatment_date_column=campaign.outcomes.treatment_date_column,
            outcome_window_days=window,
            as_of=as_of,
            campaign_id=campaign_id,
            plan=plan,
            covariate_column=covariate,
            outcome_kind=kind,
            covariate_date_column=covariate_date_column(campaign.outcomes, covariate),
            covariate_source="run_score" if source == "run_score" else None,
            run_prediction=prediction,
            **offers,
        )
    except TestPlanChangedError as exc:
        raise CycleError(TEST_PLAN_CHANGED, str(exc)) from exc
    except CovariateNotBeforeCampaignError as exc:
        raise CycleError(COVARIATE_NOT_BEFORE_CAMPAIGN, str(exc), status=422) from exc
    except ValueError as exc:
        raise CycleError(CAMPAIGN_INVALID, str(exc), status=422) from exc
    if report.status is IncrementalityStatus.IMMATURE or report.rows_immature:
        return Measured(report=report, campaign=None, matured=False)
    if audit is not None:  # an outside campaign keeps the claim its numbers support (M103)
        report = label_report(report, audit.causal_basis)
    segments = segment_effects(
        storage,
        assignment,
        outcomes,
        report,
        campaign=campaign,
        outcome=campaign.outcomes,
        control_level=audit.control_level if audit is not None else None,
    )
    storage.write_model(campaign_key(campaign_id, REPORT_FILENAME), report)
    storage.write_model(campaign_key(campaign_id, SEGMENT_EFFECTS_FILENAME), segments)
    comparison = (
        compare_variant_arms(report, set_aside=campaign.variant_arms_set_aside)
        if offers.get("arm_column") == VARIANT_ARM_COLUMN
        else None
    )
    if comparison is not None:  # the messages against each other (Plan K M140, DEC-1407)
        storage.write_model(campaign_key(campaign_id, VARIANT_COMPARISON_FILENAME), comparison)
    updated = campaign.model_copy(
        update={
            "status": CampaignStatus.LIVE if report.early_look else CampaignStatus.MEASURED,
            "measured_at": report.computed_at,
        }
    )
    save_campaign(store, storage, updated)
    refresh_contacts(storage, updated, report, audit=audit, now=now)
    if pooling.enabled:  # PLAN-K (M136): the Estimated figures, beside every comparable campaign's report
        refresh_pooled_estimates(storage, store, updated, settings=pooling, now=now)
    return Measured(report=report, campaign=updated, matured=True)


def segment_effects(
    storage: Storage,
    assignment: Any,
    outcomes: Any,
    report: IncrementalityReport,
    *,
    campaign: Campaign,
    outcome: CampaignOutcomes,
    control_level: str | None = None,
) -> SegmentEffects:
    """`segment_effects.json` of a measured campaign (Plan J M104, DEC-1314): each band, segment and offer.

    The offers are the audited file's (each treated customer's offer, against the shared control), else, for
    a run that chose the offer per customer, the offer its policy gave every customer (DEC-1311 (af)).
    """
    from engine.decide.variant_arms import VARIANT_ARM_COLUMN
    from engine.measurement.measure import measure_campaign_segments
    from engine.measurement.segments import policy_offers

    offers = None
    if "offer" in assignment.columns:
        offers = assignment["offer"]
    elif VARIANT_ARM_COLUMN in assignment.columns:  # each contacted customer's message arm (Plan K M140)
        offers = assignment[VARIANT_ARM_COLUMN]
    elif campaign.intended_source == "offer_choice" and campaign.run_ids:
        offers = policy_offers(storage, campaign.run_ids[0], assignment, campaign.primary_key)
    return measure_campaign_segments(
        assignment,
        outcomes,
        report,
        primary_key=campaign.primary_key,
        outcome_column=outcome.outcome_column,
        positive_label=outcome.positive_label,
        intended_column=INTENDED_COLUMN,
        treatment_time=campaign.treatment_start,
        treatment_date_column=outcome.treatment_date_column,
        offers=offers,
        control_level=control_level,
    )


def offer_arguments(audit: AuditReadout) -> dict[str, Any]:
    """`measure_campaign`'s several-offer arguments for an audited campaign with more than one offer."""
    return {
        "arm_column": "offer",
        "arms": list(audit.offers or ()),
        "control_level": audit.control_level,
        "combine_offers": True,  # every offer together, for the Value Proof Pack (DEC-1314 (s))
    }


def covariate_date_column(outcomes: CampaignOutcomes, covariate: str | None) -> str | None:
    """The date column copied with `covariate`, when the outcomes were given that covariate (Plan J M102)."""
    if covariate is None or outcomes.covariate_column != covariate:
        return None
    return outcomes.covariate_date_column


def epoch_refusal(
    storage: Storage,
    campaign: Campaign,
    *,
    ledger_engine: Callable[[], Engine | None] | None,
    window: int | None,
    as_of: datetime,
) -> str | None:
    """`epoch_mismatch` over the campaign's runs and, for a persistent holdout, the ledger's current epoch.

    The outcomes are all in at the end of the outcome window counted from the treatment start; with no
    window, or per-row treatment dates the record does not hold, the measurement's own moment.
    `ledger_engine` is asked for the platform database only when the campaign's holdout is persistent.
    """
    from engine.holdout.assign import run_holdout_spec
    from engine.holdout.salt import HoldoutLedger
    from engine.holdout.spec import PERSISTENT_SCOPES

    run_specs = {run_id: run_holdout_spec(storage, run_id) for run_id in campaign.run_ids}
    ledger = None
    if campaign.holdout_scope in PERSISTENT_SCOPES and campaign.holdout_scope_key is not None:
        engine = ledger_engine() if ledger_engine is not None else None
        if engine is not None:
            ledger = HoldoutLedger(engine).entry(campaign.holdout_scope, campaign.holdout_scope_key)
    outcomes = campaign.outcomes
    per_row = outcomes is not None and outcomes.treatment_date_column is not None
    closes = as_of if window is None or per_row else campaign.treatment_start + timedelta(days=window)
    return epoch_mismatch(campaign, run_specs, ledger, outcomes_in_by=min(closes, as_of))


def contact_readout(
    assignment: Any,
    outcomes: Any,
    contacts: Any,
    campaign: Campaign,
    report: IncrementalityReport | None,
    *,
    unlisted: UnlistedRule,
    offers: tuple[str, ...] | None,
    now: datetime,
    source: tuple[str | None, bool] = (None, False),
) -> ContactReadout:
    """The contact readout of `campaign` from its frames; the effect on the contacted only with a report.

    `source` is the contact file's upload id and whether it was generated (DEC-1314): recorded on the readout
    so a Value Proof Pack never presents a generated contact file to finance.
    """
    from engine.measurement.reconcile import reconcile_contacts

    held = campaign.outcomes
    measured = report is not None and held is not None and outcomes is not None
    readout = reconcile_contacts(
        assignment,
        outcomes if measured else None,
        contacts,
        campaign_id=campaign.campaign_id,
        primary_key=campaign.primary_key,
        outcome_column=held.outcome_column if measured and held is not None else None,
        positive_label=held.positive_label if held is not None else None,
        outcome_kind=(report.outcome_kind or "binary") if report is not None else "binary",
        treatment_time=campaign.treatment_start,
        treatment_date_column=held.treatment_date_column if held is not None else None,
        outcome_window_days=(
            report.outcome_window_days if report is not None else campaign.outcome_window_days
        ),
        as_of=report.as_of if measured and report is not None else None,
        report_treated_rows=report.treated_rows if report is not None else None,
        report_control_rows=report.control_rows if report is not None else None,
        unlisted=unlisted,
        intended_column=INTENDED_COLUMN,
        offer_column="offer" if offers else None,
        first_offer=offers[0] if offers else None,
        computed_at=now,
    )
    upload_id, synthetic = source
    return readout.model_copy(update={"contact_upload_id": upload_id, "synthetic": synthetic})


def refresh_contacts(
    storage: Storage,
    campaign: Campaign,
    report: IncrementalityReport | None,
    *,
    audit: AuditReadout | None,
    now: datetime,
) -> None:
    """Recompute `contact_readout.json` after a (re)measurement, when the campaign has a contact file."""
    from engine.measurement.reconcile import ContactReadout

    contact_key = campaign_key(campaign.campaign_id, CONTACT_FILENAME)
    if not storage.exists(contact_key):
        return
    readout_key = campaign_key(campaign.campaign_id, CONTACT_READOUT_FILENAME)
    previous = _stored(storage, readout_key, ContactReadout)
    outcomes = (
        read_frame(storage, campaign_key(campaign.campaign_id, OUTCOMES_FILENAME))
        if campaign.outcomes is not None
        else None
    )
    readout = contact_readout(
        read_frame(storage, campaign_key(campaign.campaign_id, ASSIGNMENT_FILENAME)),
        outcomes,
        read_frame(storage, contact_key),
        campaign,
        report,
        unlisted=previous.unlisted_customers if previous is not None else "unknown",
        offers=audit.offers if audit is not None else None,
        now=now,
        source=(previous.contact_upload_id, previous.synthetic) if previous is not None else (None, False),
    )
    storage.write_model(readout_key, readout)


# ---------------------------------------------------------------------------
# The loop's steps
# ---------------------------------------------------------------------------
def treat_list_step(
    storage: Storage,
    store: CampaignStore,
    *,
    config: UseCaseConfig,
    client_id: str | None,
    config_root: Any,
    created_by: str,
    now: datetime,
) -> StepOutcome:
    """The newest finished scoring run without a campaign: its treat list, then its campaign record."""
    from engine.decide.treat_list import TreatListError, ensure_treat_list
    from engine.scheduling.firing import latest_scored_run

    run = latest_scored_run(storage, config.id, client_id)
    if run is None or store.list(run_id=run.run_id, limit=1) or run.finished_at is None:
        return StepOutcome("NOTHING_NEW")
    try:
        ensure_treat_list(storage, run.run_id, config_root=config_root)
    except TreatListError as exc:
        raise CycleError(getattr(exc, "code", RUN_NOT_SCORED), str(exc)) from exc
    campaign = open_campaign(
        storage,
        store,
        run,
        config,
        finished_at=run.finished_at,
        treatment_start=None,
        bands=None,
        outcome_window_days=default_outcome_window(config),
        name=None,
        created_by=created_by,
        now=now,
    )
    _LOGGER.info(
        "cycle.treat_list run=%s campaign=%s rows=%d", run.run_id, campaign.campaign_id, campaign.counts.rows
    )
    return StepOutcome(
        "TREAT_LIST_READY",
        run_id=run.run_id,
        campaign_id=campaign.campaign_id,
        alert=(
            f"The treat list of the latest scoring run for {_goal_name(config)} is ready to download (run {run.run_id}). "
            f"Its campaign {campaign.campaign_id} is recorded as sent when the run finished; enter the day it "
            "really went out on the campaign's page if it differs."
        ),
    )


def measure_step(
    storage: Storage,
    store: CampaignStore,
    connections: ConnectionStore,
    *,
    config: UseCaseConfig,
    client_id: str | None,
    pull: OutcomePullSpec,
    ledger_engine: Callable[[], Engine | None] | None,
    now: datetime,
    config_root: Path | None = None,
) -> StepOutcome:
    """Once the newest live campaign's window has closed: read its outcomes for that window and measure it.

    `config_root` is the installation's configuration root, where `configs/measurement.yaml` is read, exactly as
    `POST /campaigns/{id}/measure` reads it: Plan K M136's pooling, and Plan K M138's harm alarm.

    PLAN-K (M138, DEC-1403): when `configs/measurement.yaml` under `config_root` turns the harm alarm on, every
    interim reading is checked for harm (`engine.measurement.harm`): the measured campaign's early look, and an
    interim reading (`interim_reading`, nothing stored) of each live campaign whose window is still open. The file
    is read first, so one that cannot be read refuses the step (`ConfigError`) before anything is pulled or written.
    """
    from engine.measurement.harm import check_campaign_harm, load_harm_alarm_settings
    from engine.measurement.pull import PULL_SOURCE_FILENAME, DateWindow, pull_frame

    harm_settings = load_harm_alarm_settings(config_root)
    live = [
        campaign
        for campaign in store.list(use_case_id=config.id, limit=None)
        if campaign.kind is CampaignKind.SCORED
        and campaign.status is CampaignStatus.LIVE
        and _client_matches(storage, campaign, client_id)
    ]
    if not live:
        return StepOutcome("NOTHING_TO_MEASURE")
    closed = [campaign for campaign in live if _window_end(campaign) <= now]
    # PLAN-K (M138): the open windows are read first and nothing is written until every reading has succeeded,
    # so a failed pull or measurement leaves no alarm behind whose alert the failed firing never raised.
    interim = (
        _interim_readings(storage, connections, live, config=config, pull=pull, now=now)
        if harm_settings.enabled
        else []
    )
    if not closed:
        newest = max(live, key=lambda campaign: (campaign.treatment_start, campaign.campaign_id))
        harms = _check_interim(storage, interim, settings=harm_settings, config_root=config_root, now=now)
        return StepOutcome("CAMPAIGN_NOT_MATURED", campaign_id=newest.campaign_id, harms=harms)
    campaign = max(closed, key=lambda campaign: (campaign.treatment_start, campaign.campaign_id))
    window = DateWindow(
        column=pull.date_column,
        date_from=campaign.treatment_start.date(),
        date_to=min(_window_end(campaign), now).date(),
    )
    frame, record = pull_frame(
        connections,
        pull.connection_id,
        pull.selection,
        window=window,
        limit_bytes=config.validation.max_file_size_mb * 1024 * 1024,
        now=now,
    )
    # The table's columns are checked before anything is stored: a table without its outcome leaves no copy.
    outcome_columns(
        [str(name) for name in frame.columns],
        campaign,
        config=config,
        outcome_column=pull.outcome_column,
        treatment_date_column=None,
        covariate_column=None,
        covariate_date_column=None,
    )
    named = record.table or record.path or "outcomes"
    outcomes_key = campaign_key(campaign.campaign_id, OUTCOMES_FILENAME)
    earlier = storage.read_bytes(outcomes_key) if storage.exists(outcomes_key) else None
    upload = store_frame_upload(
        storage,
        config,
        frame,
        file_name=f"{named} {window.date_from.isoformat()} to {window.date_to.isoformat()}",
        mode=RunMode.SCORE,
        now=now,
    )
    given: Campaign | None = None
    try:
        storage.write_model(upload_key(upload.upload_id, PULL_SOURCE_FILENAME), record)
        given = record_outcomes(
            storage,
            store,
            campaign,
            frame,
            upload_id=upload.upload_id,
            file_name=upload.file_name,
            config=config,
            outcome_column=pull.outcome_column,
            positive_label=pull.positive_label,
            treatment_date_column=None,
            covariate_column=None,
            covariate_date_column=None,
            now=now,
        )
        measured = measure_recorded(
            storage,
            store,
            given,
            as_of=now,
            outcome_window_days=None,
            covariate_column=None,
            outcome_kind=None,
            ledger_engine=ledger_engine,
            now=now,
            config_root=config_root,  # PLAN-K (M136): pooling reads this installation's measurement.yaml
        )
    except CycleError:
        # Refused before any of the measurement was written: the campaign is put back as it was and this
        # pull's copy removed, so a firing that fails every day does not keep a new copy of the rows each time.
        if given is not None:
            if earlier is not None:
                storage.write_bytes(outcomes_key, earlier)
            else:
                _discard(storage, outcomes_key)
            save_campaign(store, storage, campaign)
        _discard_upload(storage, upload.upload_id)
        raise
    except BaseException:
        if given is None:  # nothing refers to the copy yet
            _discard_upload(storage, upload.upload_id)
        raise
    harm = check_campaign_harm(  # PLAN-K (M138): None when the alarm is off or the reading is final
        storage,
        measured.campaign or given or campaign,
        measured.report,
        root=config_root,
        now=now,
        settings=harm_settings,
    )
    harms = (
        *((harm,) if harm is not None else ()),
        *_check_interim(storage, interim, settings=harm_settings, config_root=config_root, now=now),
    )
    if not measured.matured:
        return StepOutcome("CAMPAIGN_NOT_MATURED", campaign_id=campaign.campaign_id, harms=harms)
    if measured.report.early_look:
        return StepOutcome("EARLY_LOOK", campaign_id=campaign.campaign_id, harms=harms)
    _LOGGER.info("cycle.measure campaign=%s rows=%d", campaign.campaign_id, record.rows)
    return StepOutcome(
        "CAMPAIGN_MEASURED",
        run_id=campaign.run_ids[0] if campaign.run_ids else None,
        campaign_id=campaign.campaign_id,
        harms=harms,
        alert=(
            f"The campaign {campaign.campaign_id} for {_goal_name(config)} has been measured: its outcomes were read "
            f"from the saved connection for {window.date_from.isoformat()} to {window.date_to.isoformat()}. "
            "Open the campaign to see the result."
        ),
    )


# ---------------------------------------------------------------------------
# PLAN-K (M138, DEC-1403): the harm alarm's interim reading of an open window
# ---------------------------------------------------------------------------
def _interim_readings(
    storage: Storage,
    connections: ConnectionStore,
    campaigns: list[Campaign],
    *,
    config: UseCaseConfig,
    pull: OutcomePullSpec,
    now: datetime,
) -> list[tuple[Campaign, IncrementalityReport]]:
    """Each live campaign whose window is still open, read as it stands at `now` (`interim_reading`).

    The outcomes recorded so far are pulled from the step's saved connection (`[treatment start, now]`) and read
    in memory; nothing is stored. A campaign sent later than now is skipped: nothing can have happened yet.
    Raises `ConnectorError` and `CycleError` as the measure step does.
    """
    from engine.measurement.pull import DateWindow, pull_frame

    opened = [
        campaign for campaign in campaigns if campaign.treatment_start < now and _window_end(campaign) > now
    ]
    readings: list[tuple[Campaign, IncrementalityReport]] = []
    for campaign in sorted(opened, key=lambda item: (item.treatment_start, item.campaign_id)):
        window = DateWindow(
            column=pull.date_column, date_from=campaign.treatment_start.date(), date_to=now.date()
        )
        frame, _ = pull_frame(
            connections,
            pull.connection_id,
            pull.selection,
            window=window,
            limit_bytes=config.validation.max_file_size_mb * 1024 * 1024,
            now=now,
        )
        outcome, _ = outcome_columns(
            [str(name) for name in frame.columns],
            campaign,
            config=config,
            outcome_column=pull.outcome_column,
            treatment_date_column=None,
            covariate_column=None,
            covariate_date_column=None,
        )
        report = interim_reading(
            storage, campaign, frame, outcome_column=outcome, positive_label=pull.positive_label, now=now
        )
        _LOGGER.info("cycle.interim campaign=%s rows=%d", campaign.campaign_id, len(frame.index))
        readings.append((campaign, report))
    return readings


def _check_interim(
    storage: Storage,
    readings: list[tuple[Campaign, IncrementalityReport]],
    *,
    settings: HarmAlarmSettings,
    config_root: Any,
    now: datetime,
) -> tuple[HarmOutcome, ...]:
    """Each interim reading checked for harm (`harm_alarm.json` written); the checks that ran."""
    from engine.measurement.harm import check_campaign_harm

    found = (
        check_campaign_harm(
            storage, campaign, report, root=config_root, now=now, settings=settings, interim=True
        )
        for campaign, report in readings
    )
    return tuple(outcome for outcome in found if outcome is not None)


def interim_reading(
    storage: Storage,
    campaign: Campaign,
    outcomes: Any,
    *,
    outcome_column: str,
    positive_label: str | None,
    now: datetime,
) -> IncrementalityReport:
    """A campaign whose outcome window is still open, read as it stands at `now`, in memory (Plan K M138).

    Each customer with an outcome recorded so far is counted as it stands: the window is cut to the whole days
    since the campaign went out, so every customer is read over exactly the same days whichever group they are
    in, and the two groups stay comparable however early the reading is (a customer with no outcome row yet is
    left out, never counted as a non-conversion, as the measurement always does). That is a reading for the harm alarm only: it is
    never stored, gives no verdict and changes nothing on the campaign, and the plan is not checked against it
    (its window is the planned one cut short on purpose). With a registered plan the report carries the plan's
    hash and `early_look`. The outcome is read as the plan registered it (else yes/no); a covariate is not used,
    since the step pulls none. Raises `CycleError` (`CAMPAIGN_INVALID`) for outcomes the measurement refuses.
    """
    from engine.measurement.audit import AUDIT_FILENAME, AuditReadout
    from engine.measurement.measure import measure_campaign
    from engine.measurement.plan import TestPlan, is_early_look

    campaign_id = campaign.campaign_id
    assignment = read_frame(storage, campaign_key(campaign_id, ASSIGNMENT_FILENAME))
    plan = _stored(storage, campaign_key(campaign_id, TEST_PLAN_FILENAME), TestPlan)
    audit: AuditReadout | None = _stored(storage, campaign_key(campaign_id, AUDIT_FILENAME), AuditReadout)
    offers = {} if audit is None or not audit.offers else offer_arguments(audit)
    elapsed = max((now - campaign.treatment_start).days, 0)
    try:
        report = measure_campaign(
            assignment,
            outcomes,
            run_id=campaign.run_ids[0] if campaign.run_ids else campaign_id,
            primary_key=campaign.primary_key,
            outcome_column=outcome_column,
            positive_label=positive_label,
            intended_column=INTENDED_COLUMN,
            treatment_time=campaign.treatment_start,
            outcome_window_days=elapsed,
            as_of=now,
            campaign_id=campaign_id,
            outcome_kind=plan.outcome_kind if plan is not None else "binary",
            **offers,
        )
    except ValueError as exc:
        raise CycleError(CAMPAIGN_INVALID, str(exc), status=422) from exc
    if plan is None:
        return report
    return report.model_copy(
        update={"test_plan_hash": plan.plan_hash, "early_look": is_early_look(plan, now)}
    )


def learn_step(
    storage: Storage,
    store: CampaignStore,
    registry: ModelRegistry,
    jobs: JobRunner,
    *,
    config: UseCaseConfig,
    client_id: str | None,
    config_root: Any,
    principal: Principal,
    client_tag: str | None,
    now: datetime,
    before_start: Callable[[], None] | None = None,
) -> StepOutcome:
    """The newest measured campaign, unless it was learned from already: the next model, as a challenger.

    `before_start` is called once the campaign is known to teach a model, just before anything of the run
    is written (the firing's run cost gate, Plan J M108): a step with nothing to learn, or a campaign
    refused, never reaches it. Whatever it raises propagates, and no refusal marker is written for it.
    """
    measured = [
        campaign
        for campaign in store.list(use_case_id=config.id, limit=None)
        if campaign.kind is CampaignKind.SCORED
        and campaign.status is CampaignStatus.MEASURED
        and _client_matches(storage, campaign, client_id)
    ]
    if not measured:
        return StepOutcome("NOTHING_TO_LEARN")
    campaign = max(measured, key=lambda item: (item.treatment_start, item.campaign_id))
    if storage.exists(campaign_key(campaign.campaign_id, LEARNED_FILENAME)):
        return StepOutcome("NOTHING_TO_LEARN", campaign_id=campaign.campaign_id)
    refused: CampaignLearnRefused | None = _stored(
        storage, campaign_key(campaign.campaign_id, LEARN_REFUSED_FILENAME), CampaignLearnRefused
    )
    if refused is not None and refused.measured_at == campaign.measured_at:
        # Refused once already, with its alert: the same measurement would be refused for the same reason.
        return StepOutcome("LEARN_REFUSED", campaign_id=campaign.campaign_id)
    try:
        started = learn_from_campaign(
            storage,
            registry,
            jobs,
            campaign=campaign,
            config_root=config_root,
            principal=principal,
            client_tag=client_tag,
            now=now,
            before_start=before_start,
        )
    except CycleError as exc:
        storage.write_model(
            campaign_key(campaign.campaign_id, LEARN_REFUSED_FILENAME),
            CampaignLearnRefused(
                campaign_id=campaign.campaign_id,
                code=exc.code,
                refused_at=now,
                measured_at=campaign.measured_at,
            ),
        )
        raise
    return StepOutcome(
        "LEARNING_STARTED", run_id=started.run_id, running=True, campaign_id=campaign.campaign_id
    )


def learn_from_campaign(
    storage: Storage,
    registry: ModelRegistry,
    jobs: JobRunner,
    *,
    campaign: Campaign,
    config_root: Any,
    principal: Principal,
    client_tag: str | None,
    now: datetime,
    before_start: Callable[[], None] | None = None,
) -> RunRecord:
    """Start the uplift training run that learns from a measured campaign (M106's frame), as a challenger.

    The engine half of `POST /runs/{id}/measure/learn` for a campaign: the frame is M106's
    (`build_randomised_frame` for a cycle that engaged the holdout service, refused with `LEARN_NO_OVERLAP`
    when part of its customers had no chance of contact; `build_experiment_frame` otherwise), stored as a
    training upload, checked by Phase 1's and the six uplift checks, and trained with
    `governance.approval_required` forced on, so its model always waits for an Approver.
    """
    from engine.config import ProblemType, resolve_config
    from engine.holdout.spec import HOLDOUT_REPORT_FILENAME, HoldoutAssignmentReport
    from engine.measurement.learn import LEARN_NO_OVERLAP, LEARN_RECORD_FILENAME, overlap_refusal

    if not campaign.run_ids or campaign.outcomes is None:
        raise CycleError(LEARN_NOT_READY, "This campaign has no scoring run or no outcomes to learn from.")
    run_id = campaign.run_ids[0]
    try:
        record = storage.read_model(run_key(run_id, "run.json"), RunRecord)
    except StorageError as exc:
        raise CycleError(RUN_NOT_SCORED, "The scoring run of this campaign is no longer stored.") from exc
    if record.mode is not RunMode.SCORE or record.state is not RunState.DONE:
        raise CycleError(RUN_NOT_SCORED, "A model is learned from a finished scoring run's campaign.")
    configured = resolve_config(record.use_case_id, root=config_root).config
    holdout: HoldoutAssignmentReport | None = _stored(
        storage, run_key(run_id, HOLDOUT_REPORT_FILENAME), HoldoutAssignmentReport
    )
    if holdout is not None and (refusal := overlap_refusal(holdout)) is not None:
        raise CycleError(LEARN_NO_OVERLAP, refusal)
    report = _stored(storage, campaign_key(campaign.campaign_id, REPORT_FILENAME), _report_model())
    readiness = _readiness(report, configured)
    if readiness is not None:
        raise CycleError(LEARN_NOT_READY, readiness)
    treatment, frame, learned = _experiment(storage, record, campaign, configured, holdout, now=now)
    if holdout is not None and learned is not None:
        from engine.measurement.learn import frame_refusal

        late = frame_refusal(
            learned, explore_candidates=holdout.explore_candidates, min_rows=configured.uplift.min_arm_rows
        )
        if late is not None:
            raise CycleError(LEARN_NO_OVERLAP, late)
    if before_start is not None:  # e.g. the scheduled run's cost gate: only once a run would really start
        before_start()
    upload = store_frame_upload(
        storage,
        configured,
        frame,
        file_name=f"{record.file_name or run_id} + campaign outcomes",
        mode=RunMode.TRAIN,
        now=now,
        synthetic=record.synthetic,
    )
    overrides: dict[str, Any] = {
        "target.positive_label": 1,
        "governance": {"approval_required": True},  # like a scheduled training run (DEC-743): a challenger
        "uplift.treatment_column": treatment,
    }
    if configured.problem_type is not ProblemType.UPLIFT:
        overrides["problem_type"] = ProblemType.UPLIFT.value
    started = start_learn_run(
        storage,
        registry,
        jobs,
        use_case_id=record.use_case_id,
        overrides=overrides,
        upload=upload,
        primary_key=record.primary_key,
        target=target_of(configured),
        config_root=config_root,
        requested_by=principal.user_id,
        synthetic=record.synthetic,
        client_tag=client_tag,
        now=now,
    )
    if learned is not None:
        from engine.measurement.pooling import pooled_prior  # PLAN-K (M136): information only, None when off

        storage.write_model(
            run_key(started.run_id, LEARN_RECORD_FILENAME),
            learned.model_copy(
                update={
                    "uplift_run_id": started.run_id,
                    "pooled_prior": pooled_prior(storage, campaign.campaign_id, root=config_root),
                }
            ),
        )
    storage.write_model(
        campaign_key(campaign.campaign_id, LEARNED_FILENAME),
        CampaignLearned(
            campaign_id=campaign.campaign_id, run_id=run_id, uplift_run_id=started.run_id, learned_at=now
        ),
    )
    _LOGGER.info(
        "cycle.learn campaign=%s run=%s uplift_run=%s rows=%d",
        campaign.campaign_id,
        run_id,
        started.run_id,
        len(frame.index),
    )
    return started


def start_learn_run(
    storage: Storage,
    registry: ModelRegistry,
    jobs: JobRunner,
    *,
    use_case_id: str,
    overrides: Mapping[str, Any],
    upload: StoredUpload,
    primary_key: Any,
    target: str,
    config_root: Any,
    requested_by: str,
    synthetic: bool,
    client_tag: str | None,
    now: datetime,
) -> RunRecord:
    """Check an experiment upload and start its uplift training run: `POST /uplift/runs`, call for call, minus HTTP.

    Phase 1's checks and the six uplift checks run first, and their reports are written beside the upload
    as the route writes them; a refusal is `VALIDATION_FAILED` or `UPLIFT_VALIDATION_FAILED` (409).
    """
    from engine.config import get_catalog, resolve_config
    from engine.contracts import Severity
    from engine.decide.catalogue import stamp_checked_catalogue, stamped_at_creation
    from engine.keys import normalise_key, split_config_for_key
    from engine.pipeline import Pipeline
    from engine.runs import build_job_fn, create_run, job_spec_for, write_job_spec
    from engine.stages import ingest, validate
    from engine.uplift.checks import run_uplift_checks
    from engine.uplift.contracts import UPLIFT_VALIDATION_FILENAME
    from engine.uplift.flow import check_seed

    resolved = resolve_config(use_case_id, dict(overrides), root=config_root, now=now)
    key = normalise_key(primary_key)
    resolved = split_config_for_key(resolved, key)
    config = resolved.config
    frame = ingest.read_upload(
        storage, upload.source_key, file_format="parquet", row_cap=ingest.profile_row_cap(config)
    ).frame
    report = validate.validate_for_training(
        frame,
        config,
        primary_key=key,
        target=target,
        acknowledged=config.validation.acknowledged,
        upload_id=upload.upload_id,
        row_count=upload.profile.row_count,
    )
    checked = run_uplift_checks(
        frame,
        config,
        primary_key=key,
        target=target,
        upload_id=upload.upload_id,
        acknowledged=config.validation.acknowledged,
        seed=check_seed(upload.upload_id),
    )
    storage.write_model(upload_key(upload.upload_id, UPLOAD_VALIDATION_FILENAME), report)
    storage.write_model(upload_key(upload.upload_id, UPLIFT_VALIDATION_FILENAME), checked.report)
    if not report.passed:
        count = report.error_count
        raise CycleError(
            "VALIDATION_FAILED",
            f"{count} problem{'s' if count != 1 else ''} must be fixed before the learned experiment can be used.",
        )
    if not checked.report.passed:
        blocking = [
            check.code
            for check in checked.report.checks
            if check.severity is Severity.ERROR and not check.acknowledged
        ]
        raise CycleError(
            "UPLIFT_VALIDATION_FAILED",
            "The campaign's rows cannot be used as an experiment yet: " + ", ".join(blocking) + ".",
        )
    catalog = get_catalog(config_root)
    record = create_run(
        storage,
        Pipeline(storage, registry, jobs),
        resolved=resolved,
        catalog=catalog,
        upload=upload,
        profile=upload.profile,
        report=report,
        mode=RunMode.TRAIN,
        primary_key=key,
        target=target,
        model_choice=config.uplift.learner.value,
        model_version_id=None,
        now=now,
        requested_by=requested_by,
        synthetic=synthetic,
    )
    storage.write_model(
        run_key(record.run_id, UPLIFT_VALIDATION_FILENAME),
        checked.report.model_copy(update={"run_id": record.run_id}),
    )
    if stamped_at_creation(config, scoring=False):
        stamp_checked_catalogue(
            storage, record.run_id, config, root=config_root, created_at=record.created_at
        )
    spec = job_spec_for(record, upload=upload, client_id=client_tag)
    write_job_spec(storage, spec)
    jobs.submit(spec.job_id, build_job_fn(spec, storage=storage, registry=registry))
    return record


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _report_model() -> Any:
    from engine.uplift.contracts import IncrementalityReport

    return IncrementalityReport


def _readiness(report: Any, config: UseCaseConfig) -> str | None:
    """Why a measured campaign cannot teach a model yet, or None (step 4's `learn_readiness`, M102's amount rule)."""
    from engine.uplift.measure import learn_readiness

    if report is None:
        return "The campaign has no measured result yet."
    if report.early_look:
        return "The campaign's result is an early look; a model is learned from the final result only."
    if report.outcome_kind == "continuous":
        return (
            "This campaign was measured on an amount. Learning who to contact next time needs a yes/no "
            "outcome: measure it again on one, such as whether the customer bought."
        )
    readiness = learn_readiness(report, config.uplift)
    return None if readiness.ready else readiness.reason


def _experiment(
    storage: Storage,
    record: RunRecord,
    campaign: Campaign,
    config: UseCaseConfig,
    holdout: Any,
    *,
    now: datetime,
) -> tuple[str, pd.DataFrame, Any]:
    """`(treatment column, experiment frame, learn record or None)` from the run and the campaign's outcomes."""
    import pandas as pd

    from engine.config import ResolvedConfig
    from engine.holdout.assign import HOLDOUT_ASSIGNMENT_FILENAME
    from engine.holdout.spec import effective_holdout_fraction
    from engine.measurement.learn import build_randomised_frame, delivery_from
    from engine.measurement.reconcile import ContactReadout
    from engine.runs import RUN_CONFIG_FILENAME, job_spec_key, read_job_spec
    from engine.stages import export, ingest
    from engine.uplift.measure import build_experiment_frame, treatment_column_for

    assert campaign.outcomes is not None
    try:
        spec = read_job_spec(storage, job_spec_key(record.run_id))
        read = ingest.read_upload(storage, spec.upload_key, file_format=spec.upload_format)
        if read.truncated:
            read = ingest.read_upload(
                storage, spec.upload_key, file_format=spec.upload_format, row_cap=read.row_count
            )
        inputs = read.frame
        scores = pd.read_parquet(
            io.BytesIO(storage.read_bytes(run_key(record.run_id, export.SCORES_PARQUET)))
        )
    except (StorageError, ingest.IngestError) as exc:
        raise CycleError(
            LEARN_NOT_READY,
            "The file this run scored is no longer stored, so there is nothing to learn from.",
        ) from exc
    outcomes = read_frame(storage, campaign_key(campaign.campaign_id, OUTCOMES_FILENAME))
    treatment = treatment_column_for([str(name) for name in inputs.columns])
    target = target_of(config)
    try:
        if holdout is None:
            frame = build_experiment_frame(
                inputs,
                scores,
                outcomes,
                primary_key=record.primary_key,
                outcome_column=campaign.outcomes.outcome_column,
                positive_label=campaign.outcomes.positive_label,
                target_column=target,
                treatment_column=treatment,
            )
            return treatment, frame, None
        try:
            assignment = pd.read_parquet(
                io.BytesIO(storage.read_bytes(run_key(record.run_id, HOLDOUT_ASSIGNMENT_FILENAME)))
            )
            run_config = storage.read_model(
                run_key(record.run_id, RUN_CONFIG_FILENAME), ResolvedConfig
            ).config
        except StorageError as exc:
            raise CycleError(
                LEARN_NOT_READY,
                "This run's record of who was held back and who was explored is no longer stored, so there is "
                "nothing to learn from.",
            ) from exc
        readout = _stored(
            storage, campaign_key(campaign.campaign_id, CONTACT_READOUT_FILENAME), ContactReadout
        )
        built = build_randomised_frame(
            inputs,
            scores,
            assignment,
            outcomes,
            run_config,
            primary_key=record.primary_key,
            outcome_column=campaign.outcomes.outcome_column,
            positive_label=campaign.outcomes.positive_label,
            target_column=target,
            treatment_column=treatment,
            run_id=record.run_id,
            model_id=record.model_version_id,
            holdout_fraction=effective_holdout_fraction(run_config.actions),
            explore_fraction=holdout.spec.explore_fraction,
            samples=config.uplift.bootstrap_samples,
            now=now,
            delivery=delivery_from([readout] if readout is not None else []),
        )
    except ValueError as exc:
        raise CycleError(MEASURE_INVALID, str(exc), status=422) from exc
    return treatment, built.frame, built.record


def _window_end(campaign: Campaign) -> datetime:
    """When the campaign's last outcome is in: its treatment start plus its window (the start with none)."""
    return campaign.treatment_start + timedelta(days=campaign.outcome_window_days or 0)


def _client_matches(storage: Storage, campaign: Campaign, client_id: str | None) -> bool:
    """Whether the campaign's scoring run belongs to `client_id` (any client when None)."""
    if client_id is None:
        return True
    if not campaign.run_ids:
        return False
    record = _stored(storage, run_key(campaign.run_ids[0], "run.json"), RunRecord)
    return record is not None and record.client_id == client_id


def _stored(storage: Storage, key: str, model: type[Any]) -> Any:
    try:
        return storage.read_model(key, model)
    except StorageError:
        return None


def _discard_upload(storage: Storage, upload_id: str) -> None:
    """Remove an upload `measure_step` wrote: its rows, profile, fingerprint, record and pull record."""
    from engine.measurement.pull import PULL_SOURCE_FILENAME

    names = (
        "source.parquet",
        UPLOAD_PROFILE_FILENAME,
        UPLOAD_FINGERPRINT_FILENAME,
        UPLOAD_RECORD_FILENAME,
        PULL_SOURCE_FILENAME,
    )
    _discard(storage, *(upload_key(upload_id, name) for name in names))


def _discard(storage: Storage, *keys: str) -> None:
    for key in keys:
        try:
            storage.delete(key)
        except (StorageError, OSError):  # already gone, or never written
            continue
