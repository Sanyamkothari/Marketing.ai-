"""Fixtures shared by every test module.

Only the two path fixtures live here (design §11): everything else a test needs is defined in the
module that needs it, so owners never contend over this file.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# The deterministic fake language model is a test tool: a real run with no AI service connected is
# refused with 409 AI_NOT_CONNECTED (DEC-1140), and the suite opts in here. Tests of that refusal
# switch it off for themselves. `setdefault`, so a run that exports the variable itself still wins.
os.environ.setdefault("MARKETING_AI_ALLOW_FAKE_AI", "1")

# Every test writes to a throwaway data folder, never the developer's `data/`: an app built on the real folder
# can read a live campaign run, see that this process is not running it, and mark it "stopped because the server
# restarted" (engine/campaign_run.py), and it adds uploads, runs and users to real data. A test that wants its own
# folder still sets MARKETING_AI_DATA_DIR (monkeypatch) or passes a data_dir; a run that exports the variable wins.
_SESSION_DATA_DIR = tempfile.mkdtemp(prefix="marketing-ai-tests-")
os.environ.setdefault("MARKETING_AI_DATA_DIR", _SESSION_DATA_DIR)
atexit.register(shutil.rmtree, _SESSION_DATA_DIR, True)

_REAL_DATA = Path(__file__).resolve().parent.parent / "data"


def _real_data_stamp() -> tuple[tuple[str, int], ...]:
    """The names and change times of the real `data/` folder's top two levels: what a stray write would move."""
    if not _REAL_DATA.is_dir():
        return ()
    stamp = []
    for top in _REAL_DATA.iterdir():
        try:
            stamp.append((top.name, top.stat().st_mtime_ns))
            if top.is_dir():
                stamp.extend((f"{top.name}/{c.name}", c.stat().st_mtime_ns) for c in top.iterdir())
        except OSError:
            continue
    return tuple(sorted(stamp))


@pytest.fixture(scope="session", autouse=True)
def _real_data_untouched() -> Iterator[None]:
    """Fail the run if any test changed the real `data/` folder (a test that escaped the throwaway folder)."""
    before = _real_data_stamp()
    yield
    after = _real_data_stamp()
    if after != before:
        changed = sorted(set(after) ^ set(before))[:10]
        pytest.fail(
            "the real data/ folder changed during the tests: a test escaped the throwaway folder, or the app was "
            f"running and wrote to it at the same time (stop it and run again). First changes: {changed}",
            pytrace=False,
        )


# Tests of FROZEN features (v1 plan, decision 5): the code stays and still has tests, but a push no
# longer waits for them. `make test` deselects the `frozen` marker; `make test-all` (the nightly)
# runs them. A path matches when it starts with one of these prefixes, so a prefix ending in a
# directory covers the directory and one ending in `test_x` covers `test_x*.py`. Keep what the
# "Measure the campaign" step relies on in `STILL_FAST`. Unfreeze a feature by deleting its line.
FROZEN_PATHS: tuple[str, ...] = (
    # uplift workbench and evidence extras (the measure tests stay in the fast run, see above)
    "tests/unit/uplift/",
    "tests/integration/uplift/",
    # offer catalogue and arbitration, offer choice, variant arms
    "tests/unit/decide/test_arbitrate",
    "tests/unit/decide/test_catalogue",
    "tests/unit/decide/test_offer",
    "tests/unit/decide/test_policy_offers",
    "tests/unit/decide/test_multi_arm_model",
    "tests/unit/decide/test_variant_arms",
    "tests/unit/decide/test_plan_j_codes",
    "tests/unit/decide/test_scheduled_",
    "tests/unit/decide/test_arms_card_js",
    "tests/unit/decide/test_conflicts_card_js",
    "tests/unit/decide/test_offer_choice_card_js",
    "tests/integration/decide/test_arbitration",
    "tests/integration/decide/test_catalogue",
    "tests/integration/decide/test_control_group_arbitration",
    "tests/integration/decide/test_offer",
    "tests/integration/decide/test_policy_offer",
    "tests/integration/decide/test_multi_arm_flow",
    "tests/integration/decide/test_variant_arms_journey",
    # generative copy, root-cause analysis, document assistant
    "tests/unit/generative/",
    "tests/integration/test_api_generative",
    "tests/integration/test_assistant_manage_ui",
    # Plan K agentic layer: campaign planner, ledger, MCP, compliance gate
    "tests/agentic/",
    "tests/unit/agentic/",
    "tests/unit/mcp/",
    "tests/integration/mcp/",
    "tests/unit/compliance/",
    "tests/integration/compliance/",
    # pilot and proof packs
    "tests/unit/pilot/",
    "tests/integration/pilot/",
    # schedules
    "tests/unit/production/test_schedule",
    "tests/unit/production/test_scheduling",
    "tests/unit/production/test_local_scheduler",
    "tests/unit/production/test_eventbridge_scheduler",
    "tests/unit/production/test_fire_schedule_cli",
    "tests/unit/production/test_firing",
    "tests/unit/production/test_cron",
    "tests/unit/production/test_audit_export_schedule",
    "tests/unit/measurement/test_cycle_schedules",
    "tests/integration/production/test_schedul",
    "tests/integration/production/test_scheduling",
    # AWS extras (not `test_aws_connection`: engine/llm.py reaches the pilot's AI through it)
    "tests/unit/test_aws_bootstrap",
    "tests/unit/test_aws_secrets",
    "tests/unit/test_s3_",
    "tests/unit/test_sagemaker_",
    "tests/integration/test_jobs_as_sagemaker",
    # privacy / DPDP screens and erasure (not the privacy config and consent gating the engine reads,
    # nor `test_case_privacy`, which erases from the Doctor's cases)
    "tests/unit/production/test_privacy_api_contract",
    "tests/unit/production/test_erasure",
    "tests/integration/production/test_privacy",
)

# Under a frozen prefix, but "Measure the campaign" (step 4) relies on them, so they stay in `make test`.
STILL_FAST: tuple[str, ...] = (
    "tests/unit/uplift/test_measure",
    "tests/unit/uplift/test_incrementality",
    "tests/unit/uplift/test_uplift_config",
    "tests/integration/uplift/test_measure_campaign",
    "tests/integration/uplift/test_campaign_results_phase1",
)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark every test under `FROZEN_PATHS` as `frozen` (nothing is skipped or deleted)."""
    root = Path(__file__).resolve().parent.parent
    for item in items:
        try:
            rel = Path(str(item.path)).resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        if rel.startswith(FROZEN_PATHS) and not rel.startswith(STILL_FAST):
            item.add_marker(pytest.mark.frozen)


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """The repository checkout root (the directory holding pyproject.toml)."""
    return Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def config_root(repo_root: Path) -> Path:
    """The ``configs/`` directory of the checkout."""
    return repo_root / "configs"
