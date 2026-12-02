"""Every environment-driven choice the engine makes, in one object.

Phase 1 read three environment variables from three modules. That was fine while there were
three; it does not survive Phase 4, where the storage, the job runner, the metadata store and
the LLM each have a local implementation and an AWS one, and the choice between them has to be
visible in one place rather than deduced from which variables happen to be exported.

So: one `Settings`, built from `os.environ` on demand, holding the four backend switches and the
connection fields each backend needs. Every default reproduces Phase 1 behaviour exactly - local
storage under `data/`, a two-worker thread pool, SQLite beside the artefacts, the fake LLM - so
an unset environment runs the engine it ran before this module existed.

Three rules hold here and are worth stating because they are what the module is for.

1. **Secrets arrive as environment variables and are never written down anywhere else.** No key,
   account id, bucket name or ARN belongs in a config file, a document or a commit. `postgres_dsn`
   is a :class:`~pydantic.SecretStr`, so a stray `repr()` or log line prints `**********` rather
   than a password.
2. **A backend that cannot work says so at construction.** Selecting `s3` without a bucket is a
   `SettingsError` naming the variable that is missing, not an `AttributeError` eight frames into
   a stage.
3. **Nothing is cached.** :func:`settings` reads the environment each call, so a test that patches
   `MARKETING_AI_DATA_DIR` changes the next call's answer, exactly as the three direct
   `os.environ` reads it replaces did.

This module imports nothing from `engine`: `engine.config` imports it, and `engine.config` is the
root of the engine's import graph (`tests/integration/test_engine_imports.py`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, Literal, Protocol, Self, runtime_checkable

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

__all__ = [
    "DEFAULT_CONFIG_DIR",
    "DEFAULT_DATA_DIR",
    "ENV_PREFIX",
    "ENV_VARS",
    "REGISTRY_FILENAME",
    "JobBackend",
    "LLMBackend",
    "MetadataBackend",
    "Settings",
    "SettingsError",
    "StorageBackend",
    "settings",
]

StorageBackend = Literal["local", "s3"]
"""Where artefacts live: the local filesystem (Phase 1) or S3 (Phase 4a)."""

JobBackend = Literal["thread", "sagemaker"]
"""What carries a run off the request thread: a thread pool (Phase 1) or SageMaker (Phase 4a)."""

MetadataBackend = Literal["sqlite", "postgres"]
"""Where the model registry keeps its rows: SQLite (Phase 1) or Postgres (Phase 4a)."""

LLMBackend = Literal["fake", "bedrock"]
"""Which `engine.llm.LLMClient` is built: the deterministic fake (Phase 1) or Bedrock (Phase 3a)."""

DeploymentName = Literal["local", "dev", "staging", "prod"]
"""Which deployment a process is. Names the SSM path and the Secrets Manager secret (Phase 4a)."""

LogFormat = Literal["text", "json"]
"""How log lines are rendered. `json` is the shape CloudWatch parses (Phase 4a)."""

MetricsBackend = Literal["none", "emf"]
"""Where measurements go: nowhere, or CloudWatch embedded-metric log lines (Phase 4a)."""

AuthMode = Literal["off", "local"]
"""Who a request is (Phase 4b): nobody checks (`off`, a laptop) or the built-in user store (`local`).

The identity provider of plan P5 (Cognito or the client's SSO) is a third value added by M50, when
the decision exists; until then there is nothing to name (DEC-702)."""

SchedulerBackend = Literal["none", "local", "eventbridge"]
"""What fires schedules (Phase 4b): nothing, an in-process thread (dev) or EventBridge Scheduler."""

AlertBackend = Literal["log", "sns"]
"""Where alerts go (Phase 4b): the log and the alert history only, or also an SNS topic (email)."""

UiLayout = Literal["classic", "campaigns"]
"""Which shell the UI draws (Plan M M174): today's top bar (`classic`) or the five-place sidebar (`campaigns`)."""

# --- Plan M M182 (the brand, DEC-1612) ---------------------------------------------------------------
DEFAULT_BRAND_NAME: Final[str] = "Marketing.ai"
"""The product's name in the top bar and the browser tab's title."""

DEFAULT_BRAND_LOGO_ALT: Final[str] = "Minfy"
"""What the logo is called: the built-in logo is Minfy's, and a deployment's own logo names itself here."""

DEFAULT_BRAND_COLOR: Final[str] = "#1E57BD"
"""The page's accent colour, `--brand-blue` of `ui/index.html` exactly (a test compares the two)."""

BRAND_GROUNDS: Final[Mapping[str, str]] = {
    "--surface": "#FFFFFF",
    "--bg": "#F5F6F8",
    "--soft": "#F9FAFB",
    "--p-t": "#EDF3FD",
}
"""The light backgrounds the accent colour is drawn on as text, by the token of `ui/index.html` that holds each:
the card, the page, the soft panel and the active menu item's tint (a test compares them with the page)."""

BRAND_MIN_CONTRAST: Final[float] = 4.5
"""WCAG 2.x AA for normal text: the least ratio of white text on the colour, or of the colour on a ground."""

_HEX_COLOUR: Final[re.Pattern[str]] = re.compile(r"#[0-9A-Fa-f]{6}")


def _channel(value: int) -> float:
    """One sRGB channel (0-255) as linear light, as WCAG 2.x defines it (the same maths as the UI's contrast check)."""
    scaled = value / 255
    return scaled / 12.92 if scaled <= 0.03928 else ((scaled + 0.055) / 1.055) ** 2.4


def contrast_ratio(first: str, second: str) -> float:
    """The WCAG 2.x contrast ratio, 1 to 21, of two `#RRGGBB` colours."""

    def luminance(colour: str) -> float:
        red, green, blue = (int(colour[i : i + 2], 16) for i in (1, 3, 5))
        return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)

    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


ENV_PREFIX: Final[str] = "MARKETING_AI_"
"""Every variable this module reads starts with it; nothing outside the prefix is consulted."""

DEFAULT_DATA_DIR: Final[str] = "data"
"""Phase 1's artefact root, relative to the working directory and gitignored."""

DEFAULT_CONFIG_DIR: Final[Path] = Path(__file__).resolve().parent.parent / "configs"
"""The checkout's `configs/`, used when no directory is given and none is exported."""

REGISTRY_FILENAME: Final[str] = "registry.db"
"""The SQLite registry's file name, inside :attr:`Settings.data_dir`."""

ENV_VARS: Final[Mapping[str, str]] = {
    "storage_backend": f"{ENV_PREFIX}STORAGE_BACKEND",
    "job_backend": f"{ENV_PREFIX}JOB_BACKEND",
    "metadata_backend": f"{ENV_PREFIX}METADATA_BACKEND",
    "llm_backend": f"{ENV_PREFIX}LLM_BACKEND",
    "aws_region": f"{ENV_PREFIX}AWS_REGION",
    "data_dir": f"{ENV_PREFIX}DATA_DIR",
    "config_dir": f"{ENV_PREFIX}CONFIG_DIR",
    "s3_bucket": f"{ENV_PREFIX}S3_BUCKET",
    "s3_prefix": f"{ENV_PREFIX}S3_PREFIX",
    "job_max_workers": f"{ENV_PREFIX}JOB_MAX_WORKERS",
    "sagemaker_role_arn": f"{ENV_PREFIX}SAGEMAKER_ROLE_ARN",
    "sagemaker_instance_type": f"{ENV_PREFIX}SAGEMAKER_INSTANCE_TYPE",
    "postgres_dsn": f"{ENV_PREFIX}POSTGRES_DSN",
    "bedrock_model_id": f"{ENV_PREFIX}BEDROCK_MODEL_ID",
    # --- Phase 4a. Extensions, not replacements: every name above keeps its meaning
    # (PARALLEL_WORK_PROTOCOL.md section 2).
    "env": f"{ENV_PREFIX}ENV",
    "s3_kms_key_id": f"{ENV_PREFIX}S3_KMS_KEY_ID",
    "download_url_ttl_seconds": f"{ENV_PREFIX}DOWNLOAD_URL_TTL_SECONDS",
    "local_cache_dir": f"{ENV_PREFIX}LOCAL_CACHE_DIR",
    "postgres_schema": f"{ENV_PREFIX}POSTGRES_SCHEMA",
    "sagemaker_image_uri": f"{ENV_PREFIX}SAGEMAKER_IMAGE_URI",
    "sagemaker_processing_instance_type": f"{ENV_PREFIX}SAGEMAKER_PROCESSING_INSTANCE_TYPE",
    "sagemaker_instance_count": f"{ENV_PREFIX}SAGEMAKER_INSTANCE_COUNT",
    "sagemaker_volume_size_gb": f"{ENV_PREFIX}SAGEMAKER_VOLUME_SIZE_GB",
    "sagemaker_max_runtime_seconds": f"{ENV_PREFIX}SAGEMAKER_MAX_RUNTIME_SECONDS",
    "sagemaker_max_concurrent_jobs": f"{ENV_PREFIX}SAGEMAKER_MAX_CONCURRENT_JOBS",
    "sagemaker_subnet_ids": f"{ENV_PREFIX}SAGEMAKER_SUBNET_IDS",
    "sagemaker_security_group_ids": f"{ENV_PREFIX}SAGEMAKER_SECURITY_GROUP_IDS",
    "sagemaker_job_name_prefix": f"{ENV_PREFIX}SAGEMAKER_JOB_NAME_PREFIX",
    "log_level": f"{ENV_PREFIX}LOG_LEVEL",
    "log_format": f"{ENV_PREFIX}LOG_FORMAT",
    "metrics_backend": f"{ENV_PREFIX}METRICS_BACKEND",
    "client_id": f"{ENV_PREFIX}CLIENT_ID",
    "cors_origins": f"{ENV_PREFIX}CORS_ORIGINS",
    # --- Phase 4b. Extensions again; nothing above changes meaning (DEC-701).
    "auth_mode": f"{ENV_PREFIX}AUTH_MODE",
    "auth_session_ttl_seconds": f"{ENV_PREFIX}AUTH_SESSION_TTL_SECONDS",
    "audit_export_bucket": f"{ENV_PREFIX}AUDIT_EXPORT_BUCKET",
    "audit_export_prefix": f"{ENV_PREFIX}AUDIT_EXPORT_PREFIX",
    "audit_retention_days": f"{ENV_PREFIX}AUDIT_RETENTION_DAYS",
    "scheduler_backend": f"{ENV_PREFIX}SCHEDULER_BACKEND",
    "scheduler_tick_seconds": f"{ENV_PREFIX}SCHEDULER_TICK_SECONDS",
    "scheduler_group_name": f"{ENV_PREFIX}SCHEDULER_GROUP_NAME",
    "scheduler_target_arn": f"{ENV_PREFIX}SCHEDULER_TARGET_ARN",
    "scheduler_role_arn": f"{ENV_PREFIX}SCHEDULER_ROLE_ARN",
    "alert_backend": f"{ENV_PREFIX}ALERT_BACKEND",
    "alert_sns_topic_arn": f"{ENV_PREFIX}ALERT_SNS_TOPIC_ARN",
    # --- Plan E. One more extension; nothing above changes meaning (DEC-901).
    "demo_mode": f"{ENV_PREFIX}DEMO_MODE",
    # --- Plan D (hardening). Extensions again (DEC-860, DEC-861).
    "privacy_salt": f"{ENV_PREFIX}PRIVACY_SALT",
    "login_max_failures_per_account": f"{ENV_PREFIX}LOGIN_MAX_FAILURES_PER_ACCOUNT",
    "login_max_failures_per_address": f"{ENV_PREFIX}LOGIN_MAX_FAILURES_PER_ADDRESS",
    "login_failure_window_seconds": f"{ENV_PREFIX}LOGIN_FAILURE_WINDOW_SECONDS",
    "login_lockout_seconds": f"{ENV_PREFIX}LOGIN_LOCKOUT_SECONDS",
    "trusted_proxy_hops": f"{ENV_PREFIX}TRUSTED_PROXY_HOPS",
    # --- Plan H (connections). One more extension; nothing above changes meaning (DEC-1101).
    "connections_key": f"{ENV_PREFIX}CONNECTIONS_KEY",
    # --- Configurable AI service. One more extension; nothing above changes meaning (DEC-1140).
    "allow_fake_ai": f"{ENV_PREFIX}ALLOW_FAKE_AI",
    # --- Plan J M92 (holdout). One more extension; nothing above changes meaning (DEC-1302).
    "holdout_salt": f"{ENV_PREFIX}HOLDOUT_SALT",
    # --- Plan M M174 (the new shell). One more extension; nothing above changes meaning (DEC-1604).
    "ui_layout": f"{ENV_PREFIX}UI_LAYOUT",
    # --- Plan M M182 (the brand). More extensions; nothing above changes meaning (DEC-1612).
    "brand_name": f"{ENV_PREFIX}BRAND_NAME",
    "brand_logo_url": f"{ENV_PREFIX}BRAND_LOGO_URL",
    "brand_logo_alt": f"{ENV_PREFIX}BRAND_LOGO_ALT",
    "brand_color": f"{ENV_PREFIX}BRAND_COLOR",
    # --- v1 (the test installation). One more extension; nothing above changes meaning.
    "allow_self_approval": f"{ENV_PREFIX}ALLOW_SELF_APPROVAL",
}
"""Field name to environment variable. One mapping, so docs, tests and readers agree."""

_REQUIRED_FOR: Final[Mapping[tuple[str, str], tuple[str, ...]]] = {
    ("storage_backend", "s3"): ("s3_bucket", "aws_region"),
    ("job_backend", "sagemaker"): (
        "sagemaker_role_arn",
        "sagemaker_instance_type",
        "sagemaker_image_uri",
        "aws_region",
    ),
    ("metadata_backend", "postgres"): ("postgres_dsn",),
    ("llm_backend", "bedrock"): ("bedrock_model_id", "aws_region"),
    # Phase 4b (DEC-701).
    ("scheduler_backend", "eventbridge"): ("scheduler_target_arn", "scheduler_role_arn", "aws_region"),
    ("alert_backend", "sns"): ("alert_sns_topic_arn", "aws_region"),
}
"""Which fields a non-default backend cannot work without. Checked once, at construction."""


class SettingsError(Exception):
    """A setting is missing or unreadable.

    `code` is one of SETTING_INVALID | SETTING_REQUIRED. `env_var` names the variable to fix, so
    the message can be acted on without reading this module.
    """

    def __init__(self, code: str, message: str, *, env_var: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.env_var = env_var


class Settings(BaseModel):
    """The four backend switches and the connection fields each of them needs.

    Frozen and `extra="forbid"`, like every other model in the codebase: a typo in a field name is
    a loud failure rather than an attribute that silently does nothing.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    storage_backend: StorageBackend = "local"
    job_backend: JobBackend = "thread"
    metadata_backend: MetadataBackend = "sqlite"
    llm_backend: LLMBackend = "fake"
    aws_region: str | None = Field(default=None, description="AWS region every AWS-backed client uses.")

    # --- local storage and configuration (Phase 1 reads these two) -------------------
    data_dir: Path = Field(default=Path(DEFAULT_DATA_DIR), description="Artefact root of the local store.")
    config_dir: Path | None = Field(
        default=None,
        description="Directory the YAML catalog is read from; null when nothing is exported.",
    )

    # --- storage_backend: s3 ---------------------------------------------------------
    s3_bucket: str | None = Field(default=None, description="Bucket artefacts are written to.")
    s3_prefix: str = Field(default="", description="Key prefix inside the bucket; empty means the root.")

    # --- job_backend -----------------------------------------------------------------
    job_max_workers: int = Field(default=2, ge=1, description="Concurrent runs the thread pool allows.")
    sagemaker_role_arn: str | None = Field(default=None, description="Execution role SageMaker jobs assume.")
    sagemaker_instance_type: str | None = Field(default=None, description="Instance type training jobs use.")

    # --- metadata_backend: postgres ---------------------------------------------------
    postgres_dsn: SecretStr | None = Field(default=None, description="Registry connection string.")

    # --- llm_backend: bedrock ----------------------------------------------------------
    bedrock_model_id: str | None = Field(
        default=None, description="Bedrock model id completions are sent to."
    )

    # --- Phase 4a ------------------------------------------------------------------------
    # Added fields only. Nothing above is renamed or given a new meaning, which is what
    # PARALLEL_WORK_PROTOCOL.md section 2 allows a branch to do to a shared model.
    env: DeploymentName = Field(
        default="local",
        description="Which deployment this process is; names the SSM path and the secret.",
    )
    s3_kms_key_id: str | None = Field(
        default=None, description="Customer-managed KMS key for SSE-KMS; an identifier, not a secret."
    )
    download_url_ttl_seconds: int = Field(
        default=900,
        ge=60,
        le=3600,
        description="Lifetime of a pre-signed artefact URL. A policy choice, not a measurement.",
    )
    local_cache_dir: Path | None = Field(
        default=None, description="Where the s3 store mirrors a predictor directory; null means a temp dir."
    )
    postgres_schema: str | None = Field(
        default=None, description="Schema the metadata tables live in; null uses the search path."
    )
    sagemaker_image_uri: str | None = Field(default=None, description="ECR image a SageMaker job runs.")
    sagemaker_processing_instance_type: str | None = Field(
        default=None,
        description="Instance a processing (score) job uses; falls back to sagemaker_instance_type.",
    )
    sagemaker_instance_count: int = Field(default=1, ge=1, description="Instances per job.")
    sagemaker_volume_size_gb: int | None = Field(
        default=None, description="Attached volume; null leaves the service default. A billed quantity."
    )
    sagemaker_max_runtime_seconds: int | None = Field(
        default=None, description="Job time limit; null leaves the service default in place."
    )
    sagemaker_max_concurrent_jobs: int = Field(
        default=2, ge=1, description="Jobs that may run at once before a run waits for compute."
    )
    sagemaker_subnet_ids: tuple[str, ...] = Field(
        default=(), description="Private subnets a job attaches to; empty means no VPC configuration."
    )
    sagemaker_security_group_ids: tuple[str, ...] = Field(
        default=(), description="Security groups a job attaches to."
    )
    sagemaker_job_name_prefix: str = Field(
        default="marketing-ai", description="Prefix every job name carries; also the IAM resource boundary."
    )
    log_level: str = Field(default="INFO", description="Root log level.")
    log_format: LogFormat = Field(default="text", description="`text`, or `json` for CloudWatch.")
    metrics_backend: MetricsBackend = Field(
        default="none", description="`none`, or `emf` to write CloudWatch embedded-metric log lines."
    )
    client_id: str | None = Field(
        default=None, description="Which customer this deployment serves; tags artefacts and metrics."
    )
    cors_origins: tuple[str, ...] = Field(
        default=("*",),
        description="Origins the API answers. The default is DEC-024's; refused on a prod deployment.",
    )

    # --- Phase 4b ------------------------------------------------------------------------
    # Added fields only, as Phase 4a did above (PARALLEL_WORK_PROTOCOL.md section 2). Every default
    # reproduces the behaviour before Phase 4b: nobody signs in, nothing fires on its own, an alert
    # is a log line. `auth_mode=off` is NOT refused here on a prod deployment - Phase 4a's prod
    # contexts predate the field - it is refused per request by `api/access.py`, which answers every
    # non-public route with 503 until sign-in is configured: fail closed, not fail to boot (DEC-702).
    auth_mode: AuthMode = Field(
        default="off",
        description="`off` (every request acts as the local operator) or `local` (built-in users). Off fails closed in prod.",
    )
    auth_session_ttl_seconds: int = Field(
        default=28800,
        ge=300,
        le=86400,
        description="How long a sign-in lasts. A policy choice, not a measurement.",
    )
    audit_export_bucket: str | None = Field(
        default=None,
        description="Bucket with Object Lock that audit exports are written to; null exports locally.",
    )
    audit_export_prefix: str = Field(default="audit", description="Key prefix of audit exports.")
    audit_retention_days: int = Field(
        default=2555, ge=1, le=3650, description="Object Lock retention on an exported audit file (days)."
    )
    scheduler_backend: SchedulerBackend = Field(
        default="none", description="`none`, `local` (in-process, dev) or `eventbridge`."
    )
    scheduler_tick_seconds: int = Field(
        default=60, ge=1, le=3600, description="How often the local scheduler looks for due schedules."
    )
    scheduler_group_name: str = Field(
        default="marketing-ai", description="EventBridge Scheduler group every schedule is created in."
    )
    scheduler_target_arn: str | None = Field(
        default=None, description="What EventBridge Scheduler invokes when a schedule fires."
    )
    scheduler_role_arn: str | None = Field(
        default=None, description="Role EventBridge Scheduler assumes to invoke the target."
    )
    alert_backend: AlertBackend = Field(default="log", description="`log`, or `sns` to also publish alerts.")
    alert_sns_topic_arn: str | None = Field(default=None, description="Topic alerts are published to.")

    # --- Plan E (pilot readiness) --------------------------------------------------------------
    # Added field only, defaulted off, so nothing before Plan E moves (DEC-901). On, the API serves
    # the synthetic "Demo Company" client that `scripts/seed_demo.py` seeded ahead of time, so a
    # sales or management demo never trains live or touches a real file; the screens say it is a demo.
    demo_mode: bool = Field(
        default=False,
        description="Seed and show the synthetic Demo Company client (no real data, no live training in the demo).",
    )

    # --- Plan D (hardening) ------------------------------------------------------------------
    # Added fields only (PARALLEL_WORK_PROTOCOL.md section 2). `privacy_salt` has no default in code
    # on purpose (ruling R3, DEC-860): a laptop without one gets a random salt generated once into its
    # own data directory (`engine.privacy.config.privacy_salt`), and a production API refuses to start
    # without one (`api.main`). The login limits are policy, not measurements (DEC-861).
    privacy_salt: SecretStr | None = Field(
        default=None,
        description="Salt of every principal hash (consent, erasure, audit). A secret; required on env=prod.",
    )
    login_max_failures_per_account: int = Field(
        default=5,
        ge=1,
        le=1000,
        description="Failed sign-ins for one username, within the window, before it locks.",
    )
    login_max_failures_per_address: int = Field(
        default=20,
        ge=1,
        le=100000,
        description="Failed sign-ins from one client address, within the window, before it locks.",
    )
    login_failure_window_seconds: int = Field(
        default=900, ge=1, le=86400, description="How far back failed sign-ins are counted."
    )
    login_lockout_seconds: int = Field(
        default=900, ge=1, le=86400, description="How long a locked username or address is refused."
    )
    trusted_proxy_hops: int = Field(
        default=0,
        ge=0,
        le=5,
        description="Proxies in front of the API whose X-Forwarded-For entries are trusted; 0 uses the peer address.",
    )

    # --- Plan H (connections) ----------------------------------------------------------------------
    # Added field only. The Fernet key that encrypts every saved connection's secrets. No default in
    # code, as for the privacy salt: a laptop without one gets a key generated once into its own data
    # directory (`engine.connections.store.connections_key`, 0600); `env=prod` refuses to save a
    # secret without one (DEC-1101).
    connections_key: SecretStr | None = Field(
        default=None,
        description="Fernet key encrypting saved connections' passwords and keys. A secret; required on env=prod.",
    )

    # --- Configurable AI service (DEC-1140) --------------------------------------------------------
    # Added field only, defaulted off. The deterministic fake language model is a test tool: with this
    # off (every real run) a language call with no AI service connected is refused with
    # 409 AI_NOT_CONNECTED instead of being answered with machine-made text. Tests and developer
    # targets that need the fake set it (`MARKETING_AI_ALLOW_FAKE_AI=1`).
    allow_fake_ai: bool = Field(
        default=False,
        description="Test/development only: let the deterministic fake answer when no AI service is connected.",
    )

    # --- Plan J M92 (holdout, DEC-1302) ------------------------------------------------------------
    # Added field only. The secret salt of the persistent holdout's membership hash
    # (`engine.holdout`). No default and no generated fallback: a persistent holdout promises the same
    # customers for months, so only a salt someone set and keeps will do. `scope: run` (the default)
    # never reads it; a persistent scope without it refuses to score (`HOLDOUT_SALT_MISSING`).
    holdout_salt: SecretStr | None = Field(
        default=None,
        description="Salt of the persistent holdout's membership hash. A secret; needed only by a persistent holdout.",
    )

    # --- Plan M M174 (the new shell, DEC-1604) -----------------------------------------------------
    # Defaults to the sidebar (`campaigns`); `classic` keeps the old top bar. It changes what the browser draws, nothing the API
    # does: `GET /auth/me` hands it to the UI, which draws the five-place sidebar and sends old links to
    # their new homes when it is `campaigns`, and today's top bar, unchanged, when it is `classic`.
    ui_layout: UiLayout = Field(
        default="campaigns",
        description="`classic` (today's top bar) or `campaigns` (the five-place sidebar). Presentation only.",
    )

    # --- Plan M M182 (the brand, DEC-1612) ---------------------------------------------------------
    # Added fields only, defaulted to today's product. They change what the browser draws, nothing the
    # API does: `GET /auth/me` hands them to the UI in a `brand` object. The defaults are today's name,
    # the built-in Minfy logo (an empty URL) and today's accent colour.
    brand_name: str = Field(
        default=DEFAULT_BRAND_NAME,
        description="The product's name in the top bar and the tab's title; 1 to 40 characters.",
    )
    brand_logo_url: str = Field(
        default="",
        description="Where the logo image is: an https:// address, or a path this site serves (such as /ui/acme-logo.svg, a file placed in the image's ui/ directory); empty draws the built-in logo, and so does an image that fails to load.",
    )
    brand_logo_alt: str = Field(
        default=DEFAULT_BRAND_LOGO_ALT,
        description="What the logo is called, for people who cannot see it; 1 to 80 characters.",
    )
    brand_color: str = Field(
        default=DEFAULT_BRAND_COLOR,
        description="The accent colour as #RRGGBB; refused when it fails WCAG AA contrast on the page.",
    )

    # --- v1 (the test installation): one person may approve their own work ---------------------------
    # Added field only, defaulted to today's rule (DEC-862: whoever started a model's training, or asked for
    # a message's words, may not approve it). On, a signed-in person holding Approver may approve their own
    # model or message after reviewing it; the decision's audit event then says `self_approval: true`, so the
    # trail shows it was not a second pair of eyes. Refused on `env=prod` (see `_check_phase_4a_coherence`).
    allow_self_approval: bool = Field(
        default=False,
        description="Let an Approver approve a model they trained, or messages they asked for, after reviewing it. Audited; refused on env=prod.",
    )

    @field_validator("brand_name", "brand_logo_alt")
    @classmethod
    def _brand_text(cls, value: str, info: ValidationInfo) -> str:
        """A name is one line of printable text, trimmed (it is drawn in the bar and the tab's title)."""
        limit = 40 if info.field_name == "brand_name" else 80
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("must not be empty")
        if len(cleaned) > limit:
            raise ValueError(f"must be at most {limit} characters")
        if not cleaned.isprintable():
            raise ValueError("must be one line of printable text")
        return cleaned

    @field_validator("brand_logo_url")
    @classmethod
    def _brand_logo_url(cls, value: str) -> str:
        """Empty, `https://...`, or a path from the site's root (`/ui/acme-logo.svg`); no script, data or plain-http address."""
        cleaned = value.strip()
        if not cleaned:
            return ""
        if len(cleaned) > 2048:
            raise ValueError("must be at most 2048 characters")
        if any(ch.isspace() or ch in "\"'<>\\`" or not ch.isprintable() for ch in cleaned):
            raise ValueError("must not contain spaces, quotes, angle brackets or backslashes")
        if cleaned.startswith("/") and not cleaned.startswith("//"):
            return cleaned
        if cleaned.startswith("https://") and len(cleaned) > len("https://"):
            return cleaned
        raise ValueError("must start with https:// or be a path this site serves, such as /ui/acme-logo.svg")

    @field_validator("brand_color")
    @classmethod
    def _brand_color(cls, value: str) -> str:
        """`#RRGGBB`, in capitals, readable as white-on-colour and as colour-on-page (WCAG AA, 4.5:1)."""
        cleaned = value.strip()
        if not _HEX_COLOUR.fullmatch(cleaned):
            raise ValueError("must be a colour written as #RRGGBB, such as #1E57BD")
        colour = cleaned.upper()
        measured = [("white text on the colour", contrast_ratio("#FFFFFF", colour))]
        measured += [
            (f"the colour as text on {ground}", contrast_ratio(colour, ground))
            for ground in BRAND_GROUNDS.values()
        ]
        what, worst = min(measured, key=lambda pair: pair[1])
        if worst < BRAND_MIN_CONTRAST:
            raise ValueError(
                f"{colour} is too light to read: the contrast of {what} is {worst:.2f}:1, and WCAG AA needs "
                f"{BRAND_MIN_CONTRAST}:1. Choose a darker colour"
            )
        return colour

    @field_validator("sagemaker_subnet_ids", "sagemaker_security_group_ids", "cors_origins", mode="before")
    @classmethod
    def _split_list(cls, value: object) -> object:
        """One environment variable fills a tuple field, comma-separated (Phase 4a).

        `from_env` hands every value through as a string, and pydantic will not turn `"a,b"` into a
        two-element tuple on its own. Splitting here rather than in the loader keeps `from_env`
        exactly as Phase 1 left it.
        """
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("privacy_salt", "holdout_salt")
    @classmethod
    def _salt_long_enough(cls, value: SecretStr | None) -> SecretStr | None:
        """A salt is a secret: sixteen characters at least, never whitespace (DEC-860; the holdout's, DEC-1302)."""
        if value is not None and len(value.get_secret_value().strip()) < 16:
            raise ValueError("must be at least 16 characters")
        return value

    @field_validator("s3_prefix")
    @classmethod
    def _clean_prefix(cls, value: str) -> str:
        """A prefix is a relative key fragment: no leading slash, no dot segment, no trailing slash."""
        cleaned = value.strip("/")
        if any(segment in {".", ".."} for segment in cleaned.split("/")):
            raise ValueError("must not contain a '.' or '..' segment")
        return cleaned

    @model_validator(mode="after")
    def _check_backend_requirements(self) -> Self:
        """Refuse a backend whose connection fields are not set, naming the variable to export."""
        for (switch, value), required in _REQUIRED_FOR.items():
            if getattr(self, switch) != value:
                continue
            for name in required:
                if getattr(self, name) is None:
                    raise SettingsError(
                        "SETTING_REQUIRED",
                        f"{ENV_VARS[switch]}={value} needs {ENV_VARS[name]} to be set.",
                        env_var=ENV_VARS[name],
                    )
        return self

    @model_validator(mode="after")
    def _check_phase_4a_coherence(self) -> Self:
        """The two Phase 4a refusals that are not simply "a field is missing".

        A remote job cannot read a local disk, so `sagemaker` without `s3` is a deployment that
        would fail at its first run. And DEC-024 left CORS wide open because the Phase 1 UI is
        opened as a local file - a statement about a laptop, not about an internet-facing load
        balancer - so a production deployment that never mentions `cors_origins` must not inherit
        the laptop's answer by omission (DEC-307).
        """
        if self.job_backend == "sagemaker" and self.storage_backend != "s3":
            raise SettingsError(
                "SETTING_REQUIRED",
                f"{ENV_VARS['job_backend']}=sagemaker needs {ENV_VARS['storage_backend']}=s3: "
                "a remote job cannot read a local disk.",
                env_var=ENV_VARS["storage_backend"],
            )
        if self.env == "prod" and self.allow_self_approval:
            raise SettingsError(
                "SETTING_INVALID",
                f"{ENV_VARS['allow_self_approval']}=true is for a single-person pilot, not a production deployment: "
                "there, another Approver decides.",
                env_var=ENV_VARS["allow_self_approval"],
            )
        if self.env == "prod" and "*" in self.cors_origins:
            raise SettingsError(
                "SETTING_REQUIRED",
                f"{ENV_VARS['env']}=prod must set {ENV_VARS['cors_origins']}; "
                "'*' is the local default and is not a deployment.",
                env_var=ENV_VARS["cors_origins"],
            )
        return self

    @property
    def config_directory(self) -> Path:
        """The configuration directory, falling back to the checkout's `configs/`.

        `config_dir` stays `None` when nothing is exported, so a caller can tell "the environment
        chose this" from "nobody chose anything" - `engine.config.config_root` needs that
        distinction, because its own `DEFAULT_CONFIG_ROOT` is what a test points at an unusable
        directory to prove an explicit root never falls back to the default one.
        """
        return DEFAULT_CONFIG_DIR if self.config_dir is None else self.config_dir

    @property
    def registry_path(self) -> Path:
        """Where the SQLite registry lives; meaningless when `metadata_backend` is not sqlite."""
        return self.data_dir / REGISTRY_FILENAME

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build from `environ` (default `os.environ`); an unset variable keeps the field's default.

        An empty value is treated as unset, so `MARKETING_AI_DATA_DIR=` behaves like exporting
        nothing rather than rooting the store at the current directory.
        """
        source = os.environ if environ is None else environ
        values: dict[str, str] = {}
        for name, variable in ENV_VARS.items():
            raw = source.get(variable, "").strip()
            if raw:
                values[name] = raw
        try:
            built = cls.model_validate(values)
        except ValidationError as exc:
            raise _invalid(exc) from exc
        # An exported configuration directory is resolved, which is what `config_root` did before
        # this module existed. `data_dir` is deliberately left as given: it was relative to the
        # working directory then, and resolving it here would be a behaviour change dressed as a
        # refactor.
        if "config_dir" in values:
            return built.model_copy(update={"config_dir": Path(values["config_dir"]).resolve()})
        return built


def _invalid(exc: ValidationError) -> SettingsError:
    """Turn pydantic's report into one `SettingsError` naming the first variable at fault."""
    first = exc.errors()[0]
    field = str(first["loc"][0]) if first["loc"] else ""
    variable = ENV_VARS.get(field, ENV_PREFIX + field.upper())
    return SettingsError(
        "SETTING_INVALID", f"{variable} is not a valid value: {first['msg']}.", env_var=variable
    )


def settings(environ: Mapping[str, str] | None = None) -> Settings:
    """The settings the process is running under, read from the environment on every call."""
    return Settings.from_env(environ)


# ===========================================================================
# Shared file (PARALLEL_WORK_PROTOCOL.md §4): three branches edit it at once.
# Add code only inside your own block, at its end. Never edit above your
# block, never reorder, never reformat the rest of the file - run `black` on
# what you paste, not on the file, if the formatter would reflow other lines.
# `tests/unit/test_shared_file_markers.py` fails if a block goes missing.
# ===========================================================================

# ---- PHASE-2 (onboarding) — append only below this line ----
# ---- END PHASE-2 ----

# ---- PHASE-3A (generative) — append only below this line ----
# ---- END PHASE-3A ----

# ---- PHASE-4A (aws) — append only below this line ----
# Everything an AWS deployment needs that a laptop does not. Nothing here imports boto3 at module
# scope: a checkout without the `aws` extra must keep importing this module for free, because
# `engine.config` imports it and `engine.config` is the root of the engine's import graph (DEC-306).

SSM_ROOT: Final[str] = "/marketing-ai"
"""Parameter Store path every deployment's parameters hang under."""

SECRET_NAME_TEMPLATE: Final[str] = "marketing-ai/{env}/app"
"""The one Secrets Manager secret a deployment reads; a flat JSON object of strings."""

SETTINGS_SOURCE_ENV_VAR: Final[str] = f"{ENV_PREFIX}SETTINGS_SOURCE"
"""`env` (the default) or `aws`. Deliberately not a `Settings` field: it selects the loader."""

NON_FIELD_ENV_VARS: Final[frozenset[str]] = frozenset(
    {
        SETTINGS_SOURCE_ENV_VAR,
        f"{ENV_PREFIX}JOB_SPEC_KEY",
        f"{ENV_PREFIX}FAILURE_PATH",
        f"{ENV_PREFIX}REQUIRE_POSTGRES",
        f"{ENV_PREFIX}TEST_DATABASE_URL",
    }
)
"""`MARKETING_AI_*` variables that are deliberately not settings.

`Settings.from_env` ignores a variable it does not recognise, so nothing refuses these at load
time. The list still has to exist, because the deployment does refuse them: `infra/compute.py`
may only put a `MARKETING_AI_*` variable on the container if it is in `ENV_VARS` or here, and
`tests/infra/test_task_definition.py` fails the build otherwise. That makes a typo in a CDK file a
red test rather than a setting that silently had no effect (DEC-304).

A name here is a name somebody decided does not describe a deployment - the job spec key the
container is handed, the failure file SageMaker reads, and the two variables the Postgres test
fixtures use.
"""

REDACTED: Final[str] = "<redacted>"

SECRET_FIELDS: Final[frozenset[str]] = frozenset(
    {"postgres_dsn", "privacy_salt", "connections_key", "holdout_salt"}
)  # privacy_salt: Plan D, DEC-860; connections_key: Plan H, DEC-1120; holdout_salt: Plan J, DEC-1302
"""Fields `redacted()` hides and `summary()` may never name."""

SUMMARY_FIELDS: Final[tuple[str, ...]] = (
    "env",
    "aws_region",
    "storage_backend",
    "metadata_backend",
    "job_backend",
    "llm_backend",
    "log_format",
    "metrics_backend",
)
"""The allow-list `summary()` renders.

An allow-list and not a filter: a field added later is absent from the startup line until somebody
deliberately adds it here, so forgetting costs a missing word rather than a leaked credential
(DEC-303).
"""


@runtime_checkable
class ParameterSource(Protocol):
    """Somewhere `settings_from_aws` reads from; `engine.aws.secrets` is the only implementation."""

    def parameters(self, prefix: str) -> Mapping[str, str]: ...

    def secret(self, name: str) -> Mapping[str, str]: ...


def ssm_prefix(env: str) -> str:
    """The Parameter Store path for `env`, with the trailing slash `GetParametersByPath` expects."""
    return f"{SSM_ROOT}/{env}/"


def secret_name(env: str) -> str:
    """The Secrets Manager secret name for `env`."""
    return SECRET_NAME_TEMPLATE.format(env=env)


def _fields_from(raw: Mapping[str, str]) -> dict[str, str]:
    """Parameter or secret keys mapped onto field names.

    A key is accepted as the bare field name (`s3_bucket`) or as its environment spelling
    (`MARKETING_AI_S3_BUCKET`), so one naming convention in Parameter Store serves both. A key
    matching neither is ignored: Parameter Store is a shared namespace, and a later phase will put
    things under it that this version knows nothing about.
    """
    by_variable = {variable: field for field, variable in ENV_VARS.items()}
    out: dict[str, str] = {}
    for key, value in raw.items():
        leaf = key.rsplit("/", 1)[-1]
        field = leaf if leaf in ENV_VARS else by_variable.get(leaf.upper())
        if field is not None and value.strip():
            out[field] = value.strip()
    return out


def settings_from_aws(
    *,
    source: ParameterSource,
    env: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Read a deployment from SSM Parameter Store and Secrets Manager, with the environment winning.

    Precedence, lowest first: SSM parameters, the Secrets Manager document, then the process
    environment (DEC-301). The environment beating AWS is the deliberate part: it is what lets an
    operator override one value on a task without editing a parameter, and what lets a test point a
    deployed shape at a local directory.
    """
    process_env = os.environ if environ is None else environ
    name = env or process_env.get(ENV_VARS["env"], "").strip() or "local"
    values: dict[str, str] = {"env": name}
    values.update(_fields_from(source.parameters(ssm_prefix(name))))
    values.update(_fields_from(source.secret(secret_name(name))))
    for field, variable in ENV_VARS.items():
        raw = process_env.get(variable, "").strip()
        if raw:
            values[field] = raw
    try:
        return Settings.model_validate(values)
    except ValidationError as exc:
        raise _invalid(exc) from exc


def load_settings(
    environ: Mapping[str, str] | None = None, *, source: ParameterSource | None = None
) -> Settings:
    """`settings()`, or the AWS loader when `MARKETING_AI_SETTINGS_SOURCE=aws`.

    The AWS branch imports `engine.aws.secrets` lazily, so a checkout without boto3 never pays for
    the import and never fails on it.
    """
    process_env = os.environ if environ is None else environ
    chosen = process_env.get(SETTINGS_SOURCE_ENV_VAR, "env").strip().lower()
    if chosen not in {"env", "aws"}:
        raise SettingsError(
            "SETTING_INVALID",
            f"{SETTINGS_SOURCE_ENV_VAR} must be 'env' or 'aws'.",
            env_var=SETTINGS_SOURCE_ENV_VAR,
        )
    if chosen == "env":
        return Settings.from_env(process_env)
    if source is None:
        # A deliberate local import: boto3 is an optional dependency (DEC-306).
        from engine.aws.secrets import AwsParameterSource

        region = process_env.get(ENV_VARS["aws_region"], "").strip() or None
        source = AwsParameterSource(region=region)
    return settings_from_aws(source=source, environ=process_env)


def redacted(config: Settings) -> dict[str, Any]:
    """Every field, with every secret replaced by `REDACTED`. Safe to log or print."""
    out: dict[str, Any] = {}
    for name in type(config).model_fields:
        value = getattr(config, name)
        out[name] = REDACTED if name in SECRET_FIELDS else _plain(value)
    return out


def summary(config: Settings) -> str:
    """One line naming the backends, for the startup log. Never renders a secret."""
    return " ".join(f"{name}={_plain(getattr(config, name))}" for name in SUMMARY_FIELDS)


def _plain(value: Any) -> Any:
    """A field rendered for a log line: paths and tuples as text, a secret never reached."""
    if isinstance(value, SecretStr):  # pragma: no cover - SECRET_FIELDS catches these first
        return REDACTED
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, tuple):
        return ",".join(str(item) for item in value)
    return value


def build_storage(config: Settings) -> Any:
    """The `Storage` this deployment describes.

    `api/deps.py` is the only place the *API* builds one, and it calls this; a SageMaker container
    has no `api/deps.py` at all and calls this too. One function, so the API and a job can never
    disagree about where the artefacts are (DEC-308).
    """
    # Deliberate local imports: `engine.storage` imports this module, so importing it at module
    # scope would be a cycle, and `engine.aws.s3_storage` needs boto3.
    from engine.storage import LocalStorage

    if config.storage_backend == "local":
        return LocalStorage(config.data_dir)
    from engine.aws.s3_storage import S3Storage

    return S3Storage(
        str(config.s3_bucket),
        prefix=config.s3_prefix,
        region_name=config.aws_region,
        kms_key_id=config.s3_kms_key_id,
        client_id=config.client_id,
        workspace=config.local_cache_dir,
    )


def build_registry(config: Settings, storage: Any) -> Any:
    """The `ModelRegistry` this deployment describes, over `storage` when it keeps files."""
    if config.metadata_backend == "sqlite":
        from engine.registry import LocalModelRegistry

        return LocalModelRegistry(config.registry_path)
    from engine.aws.postgres import postgres_store
    from engine.aws.s3_registry import S3ModelRegistry

    return S3ModelRegistry(postgres_store(config), storage)


def build_services(config: Settings) -> tuple[Any, Any]:
    """`(storage, registry)` for this deployment, built in the one order that works."""
    store = build_storage(config)
    return store, build_registry(config, store)


# ---- END PHASE-4A ----

# ---- PHASE-4B (production) — append only below this line ----
# ---- END PHASE-4B ----
# ---- PHASE-3B (uplift) — append only below this line ----
# ---- END PHASE-3B ----
# ---- PLAN-E (pilot) — append only below this line ----
# ---- END PLAN-E ----
# ---- PLAN-G (agents) — append only below this line ----
# ---- END PLAN-G ----
# ---- PLAN-J (product) — append only below this line ----
# ---- END PLAN-J ----
# ---- PLAN-L (data doctor) — append only below this line ----
# ---- END PLAN-L ----
# ---- PLAN-K (agents that check) — append only below this line ----
# ---- END PLAN-K ----
# ---- PLAN-M (simple UI) — append only below this line ----
# ---- END PLAN-M ----
# ---- PLAN-O (Data Quality Manager) — append only below this line ----
# ---- END PLAN-O ----
