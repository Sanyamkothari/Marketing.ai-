"""The run lifecycle: `POST /runs`, the history, one run, its artefacts and cancel (design §4.3-§4.7).

`POST /runs` validates **synchronously** (plan §8) and answers `409` with the whole
`ValidationReport` beside M1's error envelope when a blocking error remains, so the Setup screen's
inline list renders from one response. A run that passes gets its directory and *both* of its
documents written before the job is submitted, so the very first `GET /runs/{id}` the Running screen
issues - which can land microseconds after the `202` - always finds something true to render.

Both flows are now the real thing. A **scoring** run resolves the model version through the
engine's one resolver, validates the upload against *that* version's saved schema and pins the
resolved id on `run.json`; a **training** run runs `Pipeline.run_train`. Since M2 a training run
submitted `build_m2_job` instead - two real stages and an honest stop at `prepare` - so training
through this API could not succeed even though the flow behind it was complete; `engine.runs`
routes it to `build_train_job` now (DEC-326).

Design §5.3's `engine/runs.py` has landed, so `create_run`, `update_run`, `update_stage`,
`cancel_run` and the job bodies live there and are re-exported from here: this module is a router
again. What it gained instead is the job *spec*. `POST /runs` writes `job_spec.json` beside
`run.json` and submits `build_job_fn(spec, …)`, so the runner it hands the job to may be a thread
pool that calls the closure or a SageMaker runner that ships the spec's key to a container and
ignores it (DEC-324). `GET /runs/{id}` gives a runner that can lose a job the chance to say so
before the status document is read (DEC-325).

`RunRequest` also carries three fields Phase 2 will use and this phase cannot honour: a composite
`primary_key`, `dataset_id` and `client_id`. They are refused here rather than dropped - accepting
a request and quietly ignoring half of it is how a user comes to believe their rows were joined on
two columns when they were joined on one.

`Pipeline` is still built from the three existing dependencies here rather than from the
`get_pipeline` provider design §4.8 adds to `api/deps.py`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from api.access_policy import ROW_LEVEL_ARTEFACTS, ROW_LEVEL_DOWNLOAD, refusal_message  # Plan J M91
from api.deps import (
    ConfigRootDep,
    JobsDep,
    RegistryDep,
    SettingsDep,
    StorageDep,
    get_config_root,
    get_registry,
    get_settings,
)
from api.routes.agent_recipes import (  # Plan G (DEC-1006)
    RECIPE_ROLES_MISMATCH,
    attach_recipe_to_run,
    load_recipe,
    model_recipe,
    refuse_other_roles,
    replay_for_scoring,
    replay_on_dataset,
)
from api.routes.run_prescriptions import Prescribed, prescribed_scoring, prescribed_training  # Plan O M243
from api.routes.run_prescriptions import attach as attach_prescription
from api.routes.uploads import (
    UPLOAD_VALIDATION_FILENAME,
    http_error,
    ingest_http,
    load_upload,
    load_upload_profile,
    profile_row_cap,
    use_case_config,
)
from api.schemas import (
    ErrorBody,
    ErrorResponse,
    RunCancelResponse,
    RunCreatedResponse,
    RunDetailResponse,
    RunListResponse,
    RunRequest,
    UploadRecord,
    ValidationErrorResponse,
)
from engine.agent.contracts import DataRecipe
from engine.agent.dataset_recipe import (  # Plan L M155
    PreparedDataset,
    attach_dataset_recipe,
    dataset_key_conflict,
)
from engine.aws.run_cost import (  # Plan J M108 (DEC-1318)
    RUN_COST_NEEDS_CONFIRMATION,
    CostWatch,
    cached_price_table,
    confirmation_message,
    enforce_cost_cap,
    estimate_run_cost,
    start_cost_watch,
)
from engine.config import (
    PrimaryKey,
    ProblemType,
    ResolvedConfig,
    RunMode,
    UseCaseConfig,
    get_catalog,
    key_columns,
    resolve_config,
    sole_key,
)
from engine.contracts import (
    ARTEFACT_REGISTRY,
    TABULAR_SCHEMAS,
    DatasetProfile,
    FeatureSchema,
    ModelStatus,
    ModelVersion,
    RunError,
    RunRecord,
    RunState,
    RunStatus,
    ValidationReport,
)
from engine.decide.arbitrate import (  # Plan J M101 (DEC-1311)
    ARBITRATED_TREAT_LIST_CSV,
    ARBITRATED_TREAT_LIST_PARQUET,
    ARBITRATION_SUMMARY_FILENAME,
    ArbitrationSummary,
)
from engine.decide.catalogue import (
    CATALOGUE_STAMP_FILENAME,  # Plan J M99 (DEC-1309)
    stamp_checked_catalogue,  # Plan J M100 part B (DEC-1310)
    stamped_at_creation,  # Plan J M100 part B (DEC-1310)
)
from engine.decide.contactability import (  # Plan J M99 (DEC-1309)
    CHANNEL_CONTACTABILITY_FILENAME,
    CHANNEL_CONTACTABILITY_SUMMARY_FILENAME,
)
from engine.decide.offer_run import OFFER_CHOICE_FILENAME  # Plan J M100 part B (DEC-1310)
from engine.decide.treat_list import (  # Plan J M98 (DEC-1308)
    TREAT_LIST_CSV,
    TREAT_LIST_PARQUET,
    TREAT_LIST_SUMMARY_FILENAME,
    TreatListError,
    build_treat_list,
    ensure_treat_list,
    treat_list_awaits_gate,  # PLAN-K (M134)
)
from engine.decide.variant_arms import VARIANT_ARMS_FILENAME, VARIANT_ARMS_PARQUET  # Plan K M140 (DEC-1407)
from engine.generative.budget import load_prices  # Plan J M108 (DEC-1318)
from engine.generative.contracts import GENERATIVE_ARTEFACTS, GENERATIVE_TABULAR_SCHEMAS
from engine.holdout.assign import HOLDOUT_ASSIGNMENT_FILENAME  # Plan J M92 (DEC-1302 (e))
from engine.holdout.spec import HOLDOUT_REPORT_FILENAME  # Plan J M92 (DEC-1302 (e))
from engine.jobs import JobRunner, ReconcilingJobRunner
from engine.keys import normalise_key, split_config_for_key
from engine.model_approval import MODEL_NOT_APPROVED as _MODEL_NOT_APPROVED  # Plan M M184 (DEC-1614 (b))
from engine.model_approval import model_not_approved
from engine.onboarding.specs import DatasetManifest
from engine.pilot.demo import is_demo_client
from engine.pipeline import STATUS_FILENAME, Pipeline
from engine.registry import ModelRegistry, RegistryError
from engine.runs import (
    CREATED_ARTEFACTS,
    PROFILE_FILENAME,
    RUN_CONFIG_FILENAME,
    RUN_FILENAME,
    RUN_MANIFEST_FILENAME,
    VALIDATION_FILENAME,
    DatasetLineage,
    UploadInfo,
    build_job_fn,
    build_m2_job,
    build_score_job,
    build_train_job,
    cancel_run,
    create_run,
    fail_run,
    job_spec_for,
    update_run,
    update_stage,
    write_job_spec,
)
from engine.settings import Settings
from engine.stages import ingest, validate
from engine.stages.score import (
    CHAMPION_NOT_FOUND,
    MODEL_NOT_FOUND,
    MODEL_USE_CASE_MISMATCH,
    ScoreError,
    resolve_model_version,
)
from engine.storage import Storage, StorageError, run_key, upload_key
from engine.uplift.contracts import UPLIFT_ARTEFACTS
from engine.utils.csv_safe import formula_safe_csv
from engine.utils.logging import get_logger, log_failure
from engine.utils.time import utc_now

router: APIRouter = APIRouter(tags=["runs"])

_LOGGER = get_logger(__name__)

__all__ = [
    "ARBITRATED_LIST_FILES",
    "CONTACT_LIST_FILES",
    "CREATED_ARTEFACTS",
    "MODEL_NOT_APPROVED",
    "PROFILE_FILENAME",
    "RUN_CONFIG_FILENAME",
    "RUN_FILENAME",
    "RUN_MANIFEST_FILENAME",
    "VALIDATION_FILENAME",
    "arbitration_source_runs",
    "build_job_fn",
    "build_m2_job",
    "build_score_job",
    "build_train_job",
    "campaign_names_run",
    "cancel_run",
    "create_run",
    "job_spec_for",
    "model_not_approved_message",
    "refuse_unapproved_list",
    "refuse_unapproved_sources",
    "router",
    "unapproved_list_model",
    "update_run",
    "update_stage",
    "write_job_spec",
]
"""The router, plus the `engine.runs` names this module re-exports.

They are re-exported rather than merely moved because `api.routes.runs.create_run` is the name four
test modules and every reader of design §5.3 already know, and because a monkeypatch of a job body
has to address the module the route looks it up in. Listing them here says the imports are the
public surface of this module and not leftovers (DEC-327).
"""

SCORE_ERROR_STATUS: Final[dict[str, int]] = {
    CHAMPION_NOT_FOUND: 409,
    MODEL_NOT_FOUND: 404,
    MODEL_USE_CASE_MISMATCH: 409,
}
"""`ScoreError.code` -> HTTP status, for the codes `resolve_model_version` can raise on this route.

The registry table in `api.routes.models` works the same way, and for the same reason: a code this
router has not been taught is answered as a server fault rather than a guessed 4xx. `409` is the
status this endpoint already used for "your file and this use case do not fit together yet", and a
`model_version_id` naming a version that does not exist is a `404` like every other id in a
request body. The codes themselves are `engine.stages.score.SCORE_ERRORS`, which is where their
messages and suggestions live (DEC-052).
"""

UNMAPPED_STATUS: Final[int] = 500
"""A code this router has not been taught is a server fault, not the caller's; reported as one."""

ARTEFACT_NAME: Final[re.Pattern[str]] = re.compile(r"^[a-z_]+\.(json|csv|parquet)$")
"""Shape a URL segment must have before it is even looked up in the registry (design §4.6)."""

MEDIA_TYPES: Final[dict[str, str]] = {"json": "application/json", "csv": "text/csv"}
DEFAULT_MEDIA_TYPE: Final[str] = "application/octet-stream"

DEFAULT_LIMIT: Final[int] = 20
MAX_LIMIT: Final[int] = 100

_FINISHED: Final[frozenset[RunState]] = frozenset({RunState.DONE, RunState.SKIPPED})
_UNFINISHED: Final[frozenset[RunState]] = frozenset({RunState.PENDING, RunState.RUNNING})

UseCaseQuery = Annotated[str | None, Query(description="Keep only runs of this use case.")]
ModeQuery = Annotated[RunMode | None, Query(description="Keep only train or only score runs.")]
LimitQuery = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="How many runs to return, newest first.")]
ClientIdQuery = Annotated[
    str | None,
    Query(description="Keep only runs of this client's built datasets; a run of an upload names no client."),
]

_NOT_FOUND: dict[int | str, dict[str, object]] = {404: {"model": ErrorResponse}}
_RUN_ERRORS: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse},
    409: {"model": ValidationErrorResponse},
    422: {"model": ErrorResponse},
}


# ---------------------------------------------------------------------------
# 4.3 POST /runs
# ---------------------------------------------------------------------------
DATASET_NOT_FOUND: Final[str] = "DATASET_NOT_FOUND"
DATASET_NOT_BUILT: Final[str] = "DATASET_NOT_BUILT"
DATASET_USE_CASE_MISMATCH: Final[str] = "DATASET_USE_CASE_MISMATCH"
DATASET_CLIENT_MISMATCH: Final[str] = "DATASET_CLIENT_MISMATCH"
UPLIFT_REQUIRES_UPLIFT_ROUTE: Final[str] = "UPLIFT_REQUIRES_UPLIFT_ROUTE"
"""An uplift training run asked of `POST /runs`, which cannot run the uplift checks first (M53)."""


@dataclass(frozen=True, slots=True)
class _DatasetSource:
    """A built dataset, in the shape the upload path already consumes.

    A dataset and an upload differ in provenance, not in what a run needs from them: a storage key
    holding one row per entity, a profile of it, and a row count. Reducing the dataset to those
    three lets the whole validate-create-submit path below stay exactly as it was, which is the
    difference between Phase 2 reaching the engine and Phase 2 forking it (DEC-107).
    """

    manifest: DatasetManifest
    profile: DatasetProfile
    source_key: str

    @property
    def primary_key(self) -> PrimaryKey:
        """The dataset's own key: one column, or the entity key and the snapshot date (DEC-083)."""
        return normalise_key(list(self.manifest.primary_key))

    # --- `engine.runs.UploadInfo`, so the job path runs a dataset with no code of its own -------
    # Phase 4a's job spec, thread runner and SageMaker container read a run's source through that
    # four-property protocol. A dataset satisfies it as it stands; `lineage` carries the rest.
    @property
    def upload_id(self) -> str:
        return self.manifest.dataset_id

    @property
    def file_name(self) -> str:
        """What the Results bar calls a run's data when it came from a build rather than a file."""
        return f"{self.manifest.dataset_id} (built)"

    @property
    def file_format(self) -> Literal["csv", "parquet"]:
        return "parquet"

    @property
    def lineage(self) -> DatasetLineage:
        return DatasetLineage(
            dataset_id=self.manifest.dataset_id,
            client_id=self.manifest.client_id,
            fingerprint=self.manifest.fingerprint.hash,
        )


def _dataset_source(
    storage: Storage, dataset_id: str, *, config: UseCaseConfig, client_id: str | None
) -> _DatasetSource:
    """Resolve `dataset_id` into something a run can consume, or refuse it by name.

    Everything this checks is a question the user can act on: does the dataset exist, did its build
    actually finish, was it built for this use case, and is its key one the stages can carry. A run
    that started on a half-built dataset would train on whatever rows happened to be written.
    """
    from engine.onboarding.datasets import dataset_key

    manifest_key = dataset_key(dataset_id, "dataset_manifest.json")
    try:
        manifest = storage.read_model(manifest_key, DatasetManifest)
    except StorageError as exc:
        raise http_error(
            404,
            DATASET_NOT_FOUND,
            f"No dataset with id {dataset_id!r}. Build one from your tables first.",
        ) from exc

    frame_key = dataset_key(dataset_id, "dataset.parquet")
    if not storage.exists(frame_key):
        # A build that found a blocking check writes its report and no dataset, on purpose.
        raise http_error(
            409,
            DATASET_NOT_BUILT,
            f"Dataset {dataset_id!r} has a manifest but no rows: its build did not finish. "
            "Open the build report to see what stopped it.",
        )
    if manifest.use_case != config.id:
        raise http_error(
            409,
            DATASET_USE_CASE_MISMATCH,
            f"Dataset {dataset_id!r} was built for {manifest.use_case!r}, not {config.id!r}.",
        )
    if client_id is not None and manifest.client_id != client_id:
        raise http_error(
            409,
            DATASET_CLIENT_MISMATCH,
            f"Dataset {dataset_id!r} belongs to client {manifest.client_id!r}, not {client_id!r}.",
        )
    read = ingest.read_upload(storage, frame_key, file_format="parquet")
    profile = ingest.profile_dataset(
        read.frame,
        config,
        upload_id=dataset_id,
        file_name=f"{dataset_id}.parquet",
        file_format="parquet",
        file_size_bytes=storage.size_bytes(frame_key),
        delimiter=None,
        encoding=read.encoding,
        row_count=read.row_count,
        fingerprint=read.fingerprint,
    )
    return _DatasetSource(manifest=manifest, profile=profile, source_key=frame_key)


@router.post(
    "/runs",
    response_model=RunCreatedResponse,
    status_code=202,
    responses=_RUN_ERRORS,
    summary="Validate an upload and, when it passes, start a run",
)
def create_run_endpoint(
    body: RunRequest,
    root: ConfigRootDep,
    storage: StorageDep,
    registry: RegistryDep,
    jobs: JobsDep,
    settings: SettingsDep,
    response: Response,
    request: Request,
) -> RunCreatedResponse | JSONResponse:
    """Validate synchronously; `409` with the full report, or `202` with a run that is already pollable."""
    started = start_run(
        body,
        root=root,
        storage=storage,
        registry=registry,
        jobs=jobs,
        settings=settings,
        request=request,
        user_id=requested_by(request),
    )
    if isinstance(started, RunCreatedResponse):
        response.headers["Location"] = f"/runs/{started.run_id}"
    return started


def start_run(
    body: RunRequest,
    *,
    root: Path,
    storage: Storage,
    registry: ModelRegistry,
    jobs: JobRunner,
    settings: Settings,
    request: Request,
    user_id: str | None,
    enforce_roles: bool = True,
) -> RunCreatedResponse | JSONResponse:
    """The body of `POST /runs`, callable without a route: the campaign run starts its train and score runs here.

    The run directory, including `job_spec.json`, is complete before anything is submitted: the spec
    is what a remote runner ships to a container, so writing it after the submit would be a race
    against a job that has already started looking for it (DEC-324). `user_id` is who the run is
    recorded as requested by. `enforce_roles=False` is for a caller that already checked the
    overrides against the person's roles when it took the request (the campaign run).
    """
    own = use_case_config(body.use_case, root)  # 404 for a planned or unknown id, before anything is read
    resolved = resolve_config(body.use_case, body.overrides, root=root)
    config = resolved.config
    # PHASE-4B: a run may not loosen a setting owned by a role its caller lacks (DEC-723). Imported
    # here: api.access imports api.routes.uploads, whose package imports this module.
    from api.access import require_roles_for_run_overrides

    if enforce_roles:
        require_roles_for_run_overrides(request, use_case=own, resolved=config)
    _refuse_uplift_training(body.mode, resolved)
    catalog = get_catalog(root)

    upload: UploadRecord | None = None
    dataset: _DatasetSource | None = None
    dataset_prepared: tuple[DataRecipe, PreparedDataset] | None = None  # Plan L M155: prepared by a recipe
    file_format: Literal["csv", "parquet"]
    if body.dataset_id is not None:
        dataset = _dataset_source(storage, body.dataset_id, config=config, client_id=body.client_id)
        profile = dataset.profile
        source_key, file_format = dataset.source_key, "parquet"
        # The manifest knows what a row is and what the outcome is called; a request that repeats
        # them is honoured, a request that omits them is answered rather than refused.
        primary_key = normalise_key(body.primary_key) if body.primary_key else dataset.primary_key
        # A periodic dataset holds each customer at several dates: its rows are split by customer
        # (or by snapshot date), and run_config.json records the split as derived (DEC-083).
        resolved = split_config_for_key(resolved, primary_key)
        config = resolved.config
        target = body.target or dataset.manifest.target
    else:
        upload_id = _require_upload_id(body.upload_id)
        primary_key = sole_key(_require_primary_key(body.primary_key), what="A run")
        upload = load_upload(storage, upload_id)
        if upload.mode is not body.mode:
            raise http_error(
                409,
                "UPLOAD_MODE_MISMATCH",
                f"This file was uploaded for {upload.mode.value}. Upload it again for {body.mode.value}.",
            )
        profile = load_upload_profile(storage, upload_id)
        source_key, file_format = upload.source_key, upload.file_format
        target = body.target
    source_id: str = dataset.manifest.dataset_id if dataset is not None else upload_id

    version: ModelVersion | None = None
    # Plan O M243 (DEC-1813): the prescription the run follows; None unless one is bound.
    prescribed: Prescribed | None = None
    if body.mode is RunMode.TRAIN:
        if upload is not None:
            refuse_other_roles(
                load_recipe(storage, upload.upload_id), primary_key=primary_key, target=target, training=True
            )
        prescribed = prescribed_training(
            storage,
            config,
            upload=upload,
            primary_key=primary_key,
            target=target,
            registry=registry,
        )
        if prescribed is not None and prescribed.upload is not None and prescribed.profile is not None:
            # The file as its prescription prepares it, written beside it as Guided setup's Approve does.
            upload, profile = prescribed.upload, prescribed.profile
            source_key, file_format, source_id = upload.source_key, upload.file_format, upload.upload_id
        report = validate.validate_for_training(
            read_frame(storage, source_key, file_format, profile_row_cap(config)),
            config,
            primary_key=primary_key,
            target=target or "",
            acknowledged=config.validation.acknowledged,
            upload_id=source_id,
            row_count=profile.row_count,
        )
    else:
        # Resolved once, here, and pinned on the run record below: the file is checked against this
        # version's columns, so this version is the one that must score it, whatever is promoted
        # while the job waits in the queue.
        version = score_version(registry, config=config, version_id=body.model_version_id)
        recipe = model_recipe(storage, version)
        if upload is None and recipe is not None:
            # Plan L M155 (DEC-1553): a built dataset is prepared by the model's recipe as a scoring file is,
            # under the same roles rule; the run still names the dataset, and its job reads the prepared rows.
            # Before anything is prepared, as for a file: a refused run leaves no prepared dataset behind.
            conflict = dataset_key_conflict(recipe, key_columns(primary_key))
            if conflict is not None:
                raise http_error(409, RECIPE_ROLES_MISMATCH, conflict)
            prepared = replay_on_dataset(
                storage, config, _require_dataset(dataset).manifest.dataset_id, recipe
            )
            if isinstance(prepared, ValidationReport):
                return validation_conflict(prepared)
            dataset_prepared = (recipe, prepared)
            dataset = replace(
                _require_dataset(dataset), profile=prepared.profile, source_key=prepared.source_key
            )
            profile, source_key = prepared.profile, prepared.source_key
        sent = upload  # the file as the person sent it, before the model's recipe prepares it
        if upload is not None:
            # Before anything is prepared, as the dry run does: a refused run leaves no prepared upload.
            refuse_other_roles(recipe, primary_key=primary_key, target=None, training=False)
            # Plan G (DEC-1006): a model trained on prepared data prepares every scoring file the same
            # way, before the file is checked against its schema; a file it cannot prepare is a 409.
            replayed = replay_for_scoring(storage, config, upload, version)
            if isinstance(replayed, ValidationReport):
                storage.write_model(upload_key(upload.upload_id, UPLOAD_VALIDATION_FILENAME), replayed)
                return validation_conflict(replayed)
            upload, profile = replayed
            source_key, file_format, source_id = upload.source_key, upload.file_format, upload.upload_id
        scoring_frame = read_frame(storage, source_key, file_format, profile_row_cap(config))
        # Plan O M243 (DEC-1813): a model trained under a prescription checks the file against it first.
        prescribed = prescribed_scoring(storage, config, version, scoring_frame, sent=sent)
        report = validate.validate_against_schema(
            scoring_frame,
            storage.read_model(version.schema_key, FeatureSchema),
            primary_key=primary_key,
            config=config,
            acknowledged=config.validation.acknowledged,
            upload_id=source_id,
            row_count=profile.row_count,
        )

    if upload is not None:
        # A dataset's checks travel on its run, not back onto the dataset: a dataset is immutable
        # and several runs can read one, so writing there would have each run overwrite the last.
        storage.write_model(upload_key(upload.upload_id, UPLOAD_VALIDATION_FILENAME), report)
    if not report.passed:
        return validation_conflict(report)

    if config.governance.max_run_cost_usd is not None:
        # Plan J M108 (DEC-1318): a run above the cost cap, or one that cannot be checked against it, is
        # refused until the person confirms. Before `create_run`, so a refused run leaves nothing behind.
        # Only a configured cap reaches this: with none, the request is handled exactly as before.
        cost = estimate_run_cost(
            config,
            body.mode,
            settings=settings,
            table=cached_price_table(root),
            llm_prices=load_prices(root),
            fx=None,
        )
        if cost.needs_confirmation and not body.confirm_cost:
            raise http_error(
                409, RUN_COST_NEEDS_CONFIRMATION, confirmation_message(cost), path="confirm_cost"
            )

    # One source for the job path whichever the run read: an upload is an `UploadInfo` already, and
    # a dataset is one through `_DatasetSource`. Everything below is then the same for both.
    source: UploadInfo = upload if upload is not None else _require_dataset(dataset)
    record = create_run(
        storage,
        Pipeline(storage, registry, jobs),
        resolved=resolved,
        catalog=catalog,
        upload=source,
        dataset=dataset.lineage if dataset is not None else None,
        profile=profile,
        report=report,
        mode=body.mode,
        primary_key=primary_key,
        target=target,
        model_choice=body.model_choice or catalog.automl_choice.value,
        model_version_id=body.model_version_id if version is None else version.model_id,
        requested_by=user_id,
        # Plan J M95: an upload marked synthetic, or a dataset built from the seeded demo's raw tables.
        synthetic=(upload is not None and upload.synthetic)
        or (dataset is not None and is_demo_client(storage, dataset.manifest.client_id)),
    )
    carried: DataRecipe | None = None  # the recipe that prepared a dataset's rows, if any
    if upload is not None:
        attach_recipe_to_run(storage, upload.upload_id, record.run_id)  # Plan G (DEC-1006)
    elif dataset_prepared is not None:
        attach_dataset_recipe(storage, record.run_id, dataset_prepared[0], dataset_prepared[1].receipt)
        carried = dataset_prepared[0]
    # Plan O M243: the prescription's reference, money basis and warnings; or, with no prescription, the
    # money basis of the recipe that prepared the run (an upload's read only then).
    attach_prescription(
        storage,
        record.run_id,
        prescribed,
        config=config,
        recipe=carried,
        upload_id=upload.upload_id if upload is not None else None,
    )
    if stamped_at_creation(config, scoring=body.mode is RunMode.SCORE):
        # Plan J M100 part B (DEC-1310): the catalogue the use case's action ids were just checked against
        # (this root), stamped before the job starts, so the run is stamped and priced from the same file.
        stamp_checked_catalogue(storage, record.run_id, config, root=root, created_at=record.created_at)
    spec = job_spec_for(record, upload=source, client_id=settings.client_id)
    write_job_spec(storage, spec)
    jobs.submit(spec.job_id, build_job_fn(spec, storage=storage, registry=registry))
    if config.governance.max_run_cost_usd is not None and settings.job_backend == "sagemaker":
        # Plan J M108 (DEC-1318): watch the running cost of a capped run that the cloud bills for.
        _watch_cost(request, storage, jobs, record.run_id, settings=settings, root=root)
    return RunCreatedResponse(run_id=record.run_id)


# ---------------------------------------------------------------------------
# 4.4-4.7 reading and cancelling
# ---------------------------------------------------------------------------
@router.get("/runs", response_model=RunListResponse, summary="Run history, newest first")
def list_runs(
    storage: StorageDep,
    use_case: UseCaseQuery = None,
    mode: ModeQuery = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    client_id: ClientIdQuery = None,
) -> RunListResponse:
    """The Previous runs card. Run ids sort chronologically, so a reversed key listing is the order.

    `client_id` is the filter `RunRecord.client_id` was added for (plan section 6.5, change 4) and
    that `GET /datasets?client_id=` already offers one step upstream: without it, a screen working
    on one client's datasets could only show every client's history, and a run of another client's
    data sat one click away from being read as this client's. It matches `run.json`'s own field
    exactly, so a run of an upload - which names no client - is never listed under one
    (docs/CLIENT_ISOLATION.md). Omitting it lists every run, as before.
    """
    kept: list[RunRecord] = []
    for key in sorted(storage.list_keys("runs/"), reverse=True):
        if not key.endswith(f"/{RUN_FILENAME}"):
            continue
        try:
            record = storage.read_model(key, RunRecord)
        except (StorageError, ValueError):
            _LOGGER.warning("runs.unreadable key=%s", key)
            continue
        if use_case is not None and record.use_case_id != use_case:
            continue
        if mode is not None and record.mode is not mode:
            continue
        if client_id is not None and record.client_id != client_id:
            continue
        kept.append(record)
        if len(kept) == limit:
            break
    return RunListResponse(runs=tuple(kept))


@router.get(
    "/runs/{run_id}",
    response_model=RunDetailResponse,
    responses=_NOT_FOUND,
    summary="One run: its record and the status the Running screen polls",
)
def read_run(
    run_id: str, storage: StorageDep, jobs: JobsDep, settings: SettingsDep, root: ConfigRootDep
) -> RunDetailResponse:
    """`run.json` + `status.json` (plan §8). Both exist from the moment the `202` is returned.

    A runner whose jobs can end without this process hearing about it is asked to reconcile first
    (DEC-325). `ThreadJobRunner` is not one of those and is not asked; a remote runner is, and this
    is the poll that turns "running for ever" into the failure it has been since the container died.
    """
    record = load_run(storage, run_id)
    reconcile_run(jobs, run_id)
    record = end_orphaned_run(jobs, storage, record)
    if settings.job_backend == "sagemaker" and record.state in (RunState.PENDING, RunState.RUNNING):
        # Plan J M108 (DEC-1318): the cost cap is enforced on this poll too, whichever sees it first.
        stopped = enforce_cost_cap(storage, jobs, run_id, settings=settings, table=cached_price_table(root))
        if stopped is not None:
            record = stopped
    try:
        status = storage.read_model(run_key(run_id, STATUS_FILENAME), RunStatus)
    except StorageError as exc:
        raise run_not_found(run_id) from exc
    return RunDetailResponse(run=record, status=status)


ARTEFACT_ROUTE: Final[str] = "/runs/{run_id}/artefacts/{name}"
"""The generic artefact route; its audit event is renamed for a row-level file (Plan J M91)."""


@router.get(
    ARTEFACT_ROUTE,
    response_class=Response,
    responses=_NOT_FOUND,
    summary="One artefact of a run, whitelisted against the artefact registry",
)
def read_artefact(run_id: str, name: str, storage: StorageDep, request: Request) -> Response:
    """A whitelist, not a path join: no segment of the URL ever reaches the filesystem.

    The whitelist is the union of the predictive registry and the generative one (DEC-210): a
    root-cause or campaign-copy job writes `root_cause_summary.json`, `copy_batch.json` and the rest
    into the *run's own* directory rather than inventing a second artefact route, so this is the one
    place both maps are checked together. `GENERATIVE_ARTEFACTS`/`GENERATIVE_TABULAR_SCHEMAS` also
    name a knowledge index's own files (`doc_index_manifest.json`, `chunks.parquet`, ...), which this
    run never wrote; whitelisting them here costs nothing beyond a normal `ARTEFACT_NOT_FOUND` for a
    name this run's directory does not hold, the same 404 an unproduced predictive artefact already
    answers with.

    A file with one row per customer (`ROW_LEVEL_ARTEFACTS`) needs Analyst once sign-in is on,
    whichever route asked for it: every route that serves a run file comes through here, so this is
    the one place the rule cannot be bypassed (Plan J M91, `require_row_level_role`).
    """
    known = name in ARTEFACT_REGISTRY or name in TABULAR_SCHEMAS
    known = known or name in GENERATIVE_ARTEFACTS or name in GENERATIVE_TABULAR_SCHEMAS
    # Uplift runs write their artefacts into the run's own directory too, so Phase 1's Data, Model and
    # Output pages read them here like any other (M53; `GET /runs/{id}/uplift/{name}` stays an alias).
    known = known or name in UPLIFT_ARTEFACTS
    # An engaged run's holdout and explore flags per row (Analyst, `ROW_LEVEL_ARTEFACTS`) and its
    # aggregate summary, read by the hand-off and the delivery checks (Plan J M92, DEC-1302 (e)).
    known = known or name in (HOLDOUT_ASSIGNMENT_FILENAME, HOLDOUT_REPORT_FILENAME)
    # The treat list and summary (Plan J M98, DEC-1308)
    known = known or name in (TREAT_LIST_CSV, TREAT_LIST_PARQUET, TREAT_LIST_SUMMARY_FILENAME)
    # Per-channel contactability of a run whose use case configures channels (Plan J M99, DEC-1309):
    # the row-level flags (Analyst, `ROW_LEVEL_ARTEFACTS`) and their counts; and the catalogue the run
    # ran under, when there was one.
    known = known or name in (
        CHANNEL_CONTACTABILITY_FILENAME,
        CHANNEL_CONTACTABILITY_SUMMARY_FILENAME,
        CATALOGUE_STAMP_FILENAME,
    )
    # The arbitrated treat list and summary (Plan J M101, DEC-1311)
    known = known or name in (
        ARBITRATED_TREAT_LIST_CSV,
        ARBITRATED_TREAT_LIST_PARQUET,
        ARBITRATION_SUMMARY_FILENAME,
    )
    # The offer chosen per customer of a run of several offers (Plan J M100 part B, DEC-1310): row-level
    # (Analyst, `ROW_LEVEL_ARTEFACTS`); its summary, `offer_choice.json`, is in `UPLIFT_ARTEFACTS`.
    known = known or name == OFFER_CHOICE_FILENAME
    # Plan K M134 (DEC-1405): the compliance gate's record of a treat list - one row per customer and planned
    # channel (Analyst, `ROW_LEVEL_ARTEFACTS`) - and its summary (counts, the rules, the signed ledger entry).
    known = known or name in ("compliance_decisions.parquet", "compliance_decisions.json")
    # The message arm drawn per customer of a run with variant arms (Plan K M140, DEC-1407): row-level
    # (Analyst, `ROW_LEVEL_ARTEFACTS`), and its aggregate summary.
    known = known or name in (VARIANT_ARMS_FILENAME, VARIANT_ARMS_PARQUET)
    if not ARTEFACT_NAME.fullmatch(name) or not known:
        raise http_error(404, "ARTEFACT_UNKNOWN", f"There is no artefact called {name!r}.")
    require_row_level_role(request, name)
    load_run(storage, run_id)
    if name in CONTACT_LIST_FILES:  # Plan M final integration (DEC-1611 (p)): no list of an unapproved model
        # DEC-1620 (M190): an arbitrated list is checked against every run it was built from.
        sources = arbitration_source_runs(storage, run_id) if name in ARBITRATED_LIST_FILES else (run_id,)
        refuse_unapproved_sources(request, storage, get_registry(request), sources)
    # Plan K M134 (DEC-1405): with the compliance gate on, a list stored before it was turned on is built again.
    if name in (TREAT_LIST_CSV, TREAT_LIST_PARQUET, TREAT_LIST_SUMMARY_FILENAME) and (
        not storage.exists(run_key(run_id, name))
        or _treat_list_awaits_gate(storage, run_id, get_config_root(request))
    ):
        # Built on first request, from the run's own artefacts; a file already there is served as it is.
        # A row-level file retention removed is rebuilt from the scores, or refused in plain words once
        # they are gone too; the summary alone is not proof that the rows are still there.
        try:
            if name == TREAT_LIST_SUMMARY_FILENAME:
                ensure_treat_list(storage, run_id, config_root=get_config_root(request))
            else:
                build_treat_list(storage, run_id, config_root=get_config_root(request))
        except TreatListError as exc:
            # A run that cannot have a treat list says why, in the builder's plain words.
            raise http_error(404 if exc.code == "RUN_NOT_FOUND" else 409, exc.code, exc.message) from exc
    try:
        payload = storage.read_bytes(run_key(run_id, name))
    except StorageError as exc:
        raise http_error(404, "ARTEFACT_NOT_FOUND", f"This run has not produced {name!r}.") from exc
    if name.endswith(".csv"):  # a download, not the stored file: those are read back by the engine (M-3)
        payload = formula_safe_csv(payload)
    return Response(content=payload, media_type=media_type_for(name))


@router.get(
    "/runs/{run_id}/scores.csv",
    response_class=Response,
    responses=_NOT_FOUND,
    summary="The scored rows of a scoring run as CSV",
)
def read_scores(run_id: str, storage: StorageDep, request: Request) -> Response:
    """Registered now, produced by M4; until then every run answers `404 ARTEFACT_NOT_FOUND`."""
    return read_artefact(run_id, "scores.csv", storage, request)


@router.get(
    "/runs/{run_id}/treat_list.csv",
    response_class=Response,
    responses=_NOT_FOUND,
    summary="The treat list of a scoring run as CSV",
)
def read_treat_list(run_id: str, storage: StorageDep, request: Request) -> Response:
    """The treat list carrying offer, channel, reasons, net value and holdout (Plan J M98)."""
    return read_artefact(run_id, TREAT_LIST_CSV, storage, request)


@router.post(
    "/runs/{run_id}/cancel",
    response_model=RunCancelResponse,
    responses=_NOT_FOUND,
    summary="Ask a pending or running run to stop",
)
def cancel_run_endpoint(run_id: str, storage: StorageDep, jobs: JobsDep) -> RunCancelResponse:
    """`cancelled` is true only for a job that was still pending or running; never a 500."""
    record = load_run(storage, run_id)
    if record.state in (RunState.DONE, RunState.FAILED, RunState.CANCELLED):
        return RunCancelResponse(run_id=run_id, cancelled=False, state=record.state)
    jobs.cancel(run_id)
    cancelled = cancel_run(storage, run_id)
    return RunCancelResponse(run_id=run_id, cancelled=True, state=cancelled.state)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
# PLAN-K (M134, DEC-1405): the pre-send compliance gate.
def _treat_list_awaits_gate(storage: Storage, run_id: str, config_root: Path | None) -> bool:
    """Plan K M134: `treat_list_awaits_gate`, its configuration error answered in plain words (409)."""
    try:
        return treat_list_awaits_gate(storage, run_id, config_root=config_root)
    except TreatListError as exc:
        raise http_error(409, exc.code, exc.message) from exc


def _require_upload_id(upload_id: str | None) -> str:
    """Narrow the id `RunRequest` has already made non-null; only a wiring slip reaches it."""
    if upload_id is None:  # pragma: no cover - RunRequest refuses this shape before the route sees it
        raise http_error(422, "RUN_REQUEST_INCOMPLETE", "upload_id is required for this kind of run.")
    return upload_id


def _refuse_uplift_training(mode: RunMode, resolved: ResolvedConfig) -> None:
    """`422 UPLIFT_REQUIRES_UPLIFT_ROUTE` for a training run whose problem type resolves to uplift.

    An uplift run needs its treatment column chosen and the uplift checks passed *before* the run
    exists, which only `POST /uplift/runs` does; here the run's own validate stage would find out
    late and in generic words (docs/UPLIFT.md §3). Scoring an uplift model stays on this route: a
    scoring file needs no treatment column and is checked against the model's schema.
    """
    if mode is not RunMode.TRAIN or resolved.config.problem_type is not ProblemType.UPLIFT:
        return
    overridden = resolved.sources.get("problem_type") == "override"
    raise http_error(
        422,
        UPLIFT_REQUIRES_UPLIFT_ROUTE,
        "An uplift model is trained through POST /uplift/runs, which checks the treatment column and "
        "that it was randomly assigned before the run starts.",
        path="overrides.problem_type" if overridden else None,
    )


def _require_primary_key(primary_key: PrimaryKey | None) -> PrimaryKey:
    """Same narrowing for the key an upload-driven run cannot do without."""
    if primary_key is None:  # pragma: no cover - RunRequest refuses this shape before the route sees it
        raise http_error(422, "RUN_REQUEST_INCOMPLETE", "primary_key is required with an uploaded file.")
    return primary_key


def _require_dataset(dataset: _DatasetSource | None) -> _DatasetSource:
    """Narrow the source a run read; one of the upload and the dataset is always present."""
    if dataset is None:  # pragma: no cover - the endpoint sets one of the two on every path
        raise http_error(422, "RUN_REQUEST_INCOMPLETE", "A run needs an upload or a dataset.")
    return dataset


def read_frame(
    storage: Storage, source_key: str, file_format: Literal["csv", "parquet"], row_cap: int
) -> Any:
    """The source's rows, capped, for the checks that need values rather than statistics (DEC-045).

    Takes a key and a format rather than an `UploadRecord` so that a built dataset - which has no
    upload record and never will - reaches the same checks through the same call.
    """
    try:
        return ingest.read_upload(
            storage, source_key, file_format=file_format, row_cap=row_cap, keep_leading_zeros=True
        ).frame
    except ingest.IngestError as exc:
        raise ingest_http(exc.code, exc.message) from exc


def score_version(registry: ModelRegistry, *, config: UseCaseConfig, version_id: str | None) -> ModelVersion:
    """The version this run would score with, resolved by the engine's rule, as an HTTP refusal.

    `engine.stages.score.resolve_model_version` is that rule and the only one (DEC-054): this
    endpoint asks the predict stage which version a scoring run would use, instead of re-deriving
    the answer from the registry with a laxer rule of its own. The old local version accepted a
    `model_version_id` belonging to *another* use case - it only checked that the registry knew the
    id - so the run was accepted, the file was validated against a foreign model's schema, and the
    run then failed at the predict stage with `MODEL_USE_CASE_MISMATCH`. Now the refusal happens
    before a run directory exists, in the stage's own words.

    The codes are the stage's too, which retires this module's `NO_CHAMPION_MODEL`: there is one
    code for "this use case has no champion", `CHAMPION_NOT_FOUND`, and it is the one the engine
    raises when the same condition stops a run mid-flight (DEC-054).

    The endpoint keeps the *version*, not only its schema, because the answer is pinned on
    `run.json` and handed to the job: the file is checked against these columns, so this model is
    the one that scores it even if the champion changes before the job starts.
    """
    try:
        return resolve_model_version(config, registry=registry, model_version_id=version_id)
    except ScoreError as exc:
        raise score_http(exc) from exc


def score_http(exc: ScoreError) -> HTTPException:
    """A `ScoreError` in M1's envelope. An unmapped code is a 500: this router does not guess."""
    return http_error(SCORE_ERROR_STATUS.get(exc.code, UNMAPPED_STATUS), exc.code, exc.message)


def validation_conflict(report: ValidationReport) -> JSONResponse:
    """The `409` body of DEC-058: M1's envelope, plus the whole report under a sibling key."""
    count = report.error_count
    body = ValidationErrorResponse(
        detail=ErrorBody(
            code="VALIDATION_FAILED",
            message=f"{count} problem{'s' if count != 1 else ''} must be fixed before this data can be used.",
            path=None,
        ),
        validation=report,
    )
    return JSONResponse(status_code=409, content=body.model_dump(mode="json"))


def requested_by(request: Request) -> str | None:
    """Who is starting a run: the principal `api.access.enforce_access` resolved, or None without one.

    Recorded on `run.json` so the approval screen can keep the person who trained a model from
    approving it (Plan D M54, DEC-862). Read from the request state rather than through
    `api.access.current_principal`, which would raise on an app built without access control.
    """
    principal = getattr(request.state, "principal", None)
    user_id = getattr(principal, "user_id", None)
    return user_id if isinstance(user_id, str) else None


def require_row_level_role(request: Request, name: str) -> None:
    """Refuse a row-level file to anyone without Analyst while sign-in is on (Plan J M91, DEC-1301 (e)).

    `GET /runs/{run_id}/artefacts/{name}` is Viewer, because most of what it serves - reports,
    charts - is a result, and seeing results is what Viewer is for. A file with one row per customer
    is a copy of customer data instead, so it takes `ROW_LEVEL_DOWNLOAD`'s role, refused with the
    same `ROLE_REQUIRED` and sentence `api.access.enforce_access` uses, and the refusal's audit event
    carries `reason_code` `ROW_LEVEL_DOWNLOAD_REFUSED`. On the generic route the event's action
    becomes `runs.customer_rows_download`, so the trail tells a customer-row download from a report
    read; the dedicated routes keep their own action. Each request is still exactly one event,
    written by the audit middleware (`audit_reads` on every route that serves these files).

    With sign-in off nothing changes: the local operator holds every role, and the event keeps its
    route's action. Imported here: api.access imports api.routes.uploads, whose package imports
    this module (as `require_roles_for_run_overrides` is, DEC-723).
    """
    if name not in ROW_LEVEL_ARTEFACTS or get_settings(request).auth_mode == "off":
        return
    from api.access import current_principal, route_path, set_audit_context

    if route_path(request.scope) == ARTEFACT_ROUTE:
        set_audit_context(request, action=ROW_LEVEL_DOWNLOAD.action)
    principal = current_principal(request)
    required = ROW_LEVEL_DOWNLOAD.role
    if required is not None and not principal.has(required):
        set_audit_context(request, details={"reason_code": "ROW_LEVEL_DOWNLOAD_REFUSED"})
        raise http_error(403, "ROLE_REQUIRED", refusal_message(ROW_LEVEL_DOWNLOAD))


# ---------------------------------------------------------------------------
# Plan M final integration (DEC-1611 (p)): a contact list made with a model that is not approved is held
# ---------------------------------------------------------------------------
MODEL_NOT_APPROVED: Final[str] = _MODEL_NOT_APPROVED
"""The code, and the rule below, are `engine.model_approval`'s: one rule for the list routes and the unattended steps
(the scheduled firing, the campaign planner and its EXECUTE; Plan M M184, DEC-1614 (b))."""

CONTACT_LIST_FILES: Final[frozenset[str]] = frozenset(
    {TREAT_LIST_CSV, TREAT_LIST_PARQUET, ARBITRATED_TREAT_LIST_CSV, ARBITRATED_TREAT_LIST_PARQUET}
)
"""The files a sending tool is given (the contact list, and the cross-goal arbitrated one). Held, for a run a campaign
record names, while the model they were made with waits for approval or was turned down. `scores.csv` and the other analyst files are NOT held: a model
named explicitly may be scored at any status, to try a candidate before approving it (DEC-050)."""

ARBITRATED_LIST_FILES: Final[frozenset[str]] = frozenset(
    {ARBITRATED_TREAT_LIST_CSV, ARBITRATED_TREAT_LIST_PARQUET}
)
"""The cross-goal list (Plan J M101), built from several goals' scoring runs: held when any of them is (DEC-1620)."""


def _unapproved_list_source(
    storage: Storage, registry: ModelRegistry, run_id: str
) -> tuple[RunRecord, ModelVersion] | None:
    """`unapproved_list_model`, with the run's record (its goal names the run in a refusal)."""
    try:
        record = storage.read_model(run_key(run_id, RUN_FILENAME), RunRecord)
        resolved = storage.read_model(run_key(run_id, RUN_CONFIG_FILENAME), ResolvedConfig)
    except StorageError:
        return None
    if record.mode is not RunMode.SCORE or not record.model_version_id:
        return None
    if not resolved.config.governance.approval_required:
        return None
    try:
        version = registry.get(record.model_version_id)
    except RegistryError:
        return None
    # Plan M M184 (DEC-1614 (b)): the one rule (`engine.model_approval`); a candidate a person named is served.
    return (record, version) if model_not_approved(version, unattended=False) else None


def unapproved_list_model(storage: Storage, registry: ModelRegistry, run_id: str) -> ModelVersion | None:
    """The model version a scoring run's list was made with, when that list may not be sent; else None.

    Held only when the run's own settings (`run_config.json`) require approval and the version is waiting for it
    (`pending_approval`) or was turned down (`archived` without ever having been the champion: a rejected
    challenger; a demoted former champion keeps its `promoted_at` and stays sendable). A training run, a run with
    no model, a candidate the champion rule kept back, the champion, approval switched off, or a run or version
    that cannot be read: not held here (each is answered as before by the route itself).
    """
    held = _unapproved_list_source(storage, registry, run_id)
    return None if held is None else held[1]


def arbitration_source_runs(storage: Storage, run_id: str) -> tuple[str, ...]:
    """The scoring runs the arbitrated list kept in `run_id` was built from, `run_id` first (DEC-1620).

    Read from the `arbitration_summary.json` that `POST /decide/arbitrate` writes into every run it arbitrated next
    to that run's copy of the list (its `run_ids`), so the copy and the runs it names are always the same
    arbitration's. Just `run_id` when the run keeps no readable summary (it was never arbitrated).
    """
    try:
        summary = storage.read_model(run_key(run_id, ARBITRATION_SUMMARY_FILENAME), ArbitrationSummary)
    except (StorageError, ValidationError):
        return (run_id,)
    return tuple(dict.fromkeys((run_id, *summary.run_ids)))


def model_not_approved_message(version: ModelVersion) -> str:
    """The refusal's sentence, by where the model stands."""
    if version.status is ModelStatus.PENDING_APPROVAL:
        return (
            "This contact list was made with a new model that is still waiting for an Approver, so it cannot be "
            "downloaded, and its campaign's test plan cannot be registered, until the model is approved."
        )
    return (
        "This contact list was made with a model an Approver turned down, so it cannot be downloaded or have its "
        "campaign's test plan registered. Make the list again with the approved model."
    )


def _sources_not_approved_message(held: Sequence[tuple[str, RunRecord, ModelVersion]]) -> str:
    """The refusal's sentence for a list built from several runs: which run and goal holds it (DEC-1620)."""
    clauses = [
        f"the list of {record.use_case_name or record.use_case_id} (run {run_id}) was made with a model "
        + (
            "that is still waiting for an Approver"
            if version.status is ModelStatus.PENDING_APPROVAL
            else "an Approver turned down"
        )
        for run_id, record, version in held
    ]
    return (
        "This contact list combines several goals' lists, and "
        + "; and ".join(clauses)
        + ". It cannot be downloaded, and its campaign's test plan cannot be registered, until every model it draws "
        "on is approved, or that goal's list is made again with the approved model and the goals are arbitrated "
        "again."
    )


def campaign_names_run(request: Request, run_id: str) -> bool:
    """Whether a campaign record names `run_id` as the list it sent (`GET /campaigns?run_id=`'s own query)."""
    from api.routes.campaigns import get_campaign_store  # api.routes.campaigns imports this module

    return bool(get_campaign_store(request).list(run_id=run_id, limit=1))


def refuse_unapproved_sources(
    request: Request,
    storage: Storage,
    registry: ModelRegistry,
    run_ids: Sequence[str],
    *,
    for_campaign: bool = False,
) -> None:
    """`409 MODEL_NOT_APPROVED` when a list built from `run_ids` is held by ANY of them; the audit records why.

    Each run is judged by `unapproved_list_model` (its own settings and model). `for_campaign` is true where a
    campaign is already in hand (registering its plan). Otherwise the hold applies only to a list a campaign record
    names, through any of its runs: plan.md section 11's Phase 1 journey (train, score the second upload with the
    model it just made, download the list, no approval in between) records no campaign and is unchanged; a
    campaign's list waits for the approval wherever it is asked for. A list from several runs (an arbitrated one,
    DEC-1620) names in the refusal every run and goal that holds it; a list from one run keeps DEC-1611's sentence.
    """
    runs = tuple(dict.fromkeys(run_ids))
    held: list[tuple[str, RunRecord, ModelVersion]] = []
    for rid in runs:
        found = _unapproved_list_source(storage, registry, rid)
        if found is not None:
            held.append((rid, found[0], found[1]))
    if not held or not (for_campaign or any(campaign_names_run(request, rid) for rid in runs)):
        return
    from api.access import set_audit_context  # api.access imports this package (see require_row_level_role)

    held_run, _record, version = held[0]
    set_audit_context(
        request, details={"reason_code": MODEL_NOT_APPROVED, "model_id": version.model_id, "run_id": held_run}
    )
    message = model_not_approved_message(version) if len(runs) == 1 else _sources_not_approved_message(held)
    raise http_error(409, MODEL_NOT_APPROVED, message)


def refuse_unapproved_list(
    request: Request, storage: Storage, registry: ModelRegistry, run_id: str, *, for_campaign: bool = False
) -> None:
    """`refuse_unapproved_sources` for one run's own list (DEC-1611 (p))."""
    refuse_unapproved_sources(request, storage, registry, (run_id,), for_campaign=for_campaign)


def load_run(storage: Storage, run_id: str) -> RunRecord:
    """The run's `run.json`, or a 404 `RUN_NOT_FOUND`."""
    try:
        return storage.read_model(run_key(run_id, RUN_FILENAME), RunRecord)
    except StorageError as exc:
        raise run_not_found(run_id) from exc


def run_not_found(run_id: str) -> HTTPException:
    return http_error(404, "RUN_NOT_FOUND", f"No run with id {run_id!r}.")


def media_type_for(name: str) -> str:
    return MEDIA_TYPES.get(name.rsplit(".", 1)[-1], DEFAULT_MEDIA_TYPE)


def _watch_cost(
    request: Request, storage: Storage, jobs: JobRunner, run_id: str, *, settings: Settings, root: Path
) -> None:
    """Start the cost watcher of one run and remember it on the app, dropping the ones that ended."""
    state = request.app.state
    watches: list[CostWatch] = [w for w in getattr(state, "cost_watches", []) if w.thread.is_alive()]
    watches.append(
        start_cost_watch(storage, jobs, run_id, settings=settings, table_for=lambda: cached_price_table(root))
    )
    state.cost_watches = watches


#: How long a run's progress may stand still before a run unknown to this process counts as lost. A live run's
#: progress heartbeat rewrites `status.json` every `run_progress.HEARTBEAT_SECONDS` (5 s), so 15 minutes is far past
#: any pause: a run that a second worker, the scheduler or a script is running is never ended by this.
ORPHAN_AFTER: Final[timedelta] = timedelta(minutes=15)


def end_orphaned_run(
    jobs: JobRunner, storage: Storage, record: RunRecord, *, now: datetime | None = None
) -> RunRecord:
    """A run still "running" that nothing is running any more: it was lost in a restart.

    `ThreadJobRunner` keeps its jobs in memory, so after a restart a run that was in flight says "running" for
    ever and nothing would end it (a `ReconcilingJobRunner` such as SageMaker reconciles instead, above). Two
    things together say it is lost: this process's runner never heard of it, and its progress has not moved for
    `ORPHAN_AFTER`. It is then ended as failed with `RUN_INTERRUPTED`, the way a campaign run already ends its lost
    child (engine/campaign_run.py `_child_ended`), so the person sees why and can start it again.
    """
    if isinstance(jobs, ReconcilingJobRunner) or record.state not in _UNFINISHED:
        return record
    try:
        jobs.status(record.run_id)
        return record
    except KeyError:
        pass
    try:
        status = storage.read_model(run_key(record.run_id, STATUS_FILENAME), RunStatus)
    except StorageError:
        return record
    if (now or utc_now()) - status.updated_at < ORPHAN_AFTER:
        return record  # still moving: someone else is running it
    ended = fail_run(
        storage,
        record.run_id,
        RunError(
            code="RUN_INTERRUPTED", message="The server restarted while this ran. Start it again.", stage=None
        ),
        now=now,
    )
    return ended if ended is not None else load_run(storage, record.run_id)


def reconcile_run(jobs: JobRunner, run_id: str) -> None:
    """Let a runner that can lose a job write the ending it never got to write.

    A no-op for every runner that is not a `ReconcilingJobRunner`, which is how `ThreadJobRunner`
    pays nothing for a capability it does not need (DEC-325). A reconciliation that fails must not
    fail the read: the status document is still the answer to this request, and a runner that
    cannot reach its control plane has not made the stored documents any less true. The failure is
    logged by the exception's class, never its message (plan §13.7).
    """
    if not isinstance(jobs, ReconcilingJobRunner):
        return
    try:
        jobs.reconcile(run_id)
    except Exception as exc:  # a read must not fail because a control plane did
        log_failure(_LOGGER, "runs.reconcile", exc)
