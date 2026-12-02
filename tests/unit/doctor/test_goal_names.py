"""The server's copy of the goals' display names is the UI's (Plan O M247, DEC-1817).

`engine.doctor.goal_names.GOAL_DISPLAY_NAMES` names the goal in the sentence a person approves word for word; the
screens name goals by `ui/labels.js` `GOAL_NAMES`. This reads the UI's table and fails when the two differ.
"""

from __future__ import annotations

import re
from pathlib import Path

from engine.doctor.goal_names import GOAL_DISPLAY_NAMES

LABELS = Path(__file__).resolve().parents[3] / "ui" / "labels.js"


def _ui_goal_names() -> dict[str, str]:
    text = LABELS.read_text(encoding="utf-8")
    block = re.search(r"export const GOAL_NAMES = Object\.freeze\(\{(.*?)\}\);", text, re.S)
    assert block is not None, "GOAL_NAMES is no longer where this test reads it"
    pairs = re.findall(r'^\s*"?([a-z0-9-]+)"?\s*:\s*"([^"]+)",?\s*$', block.group(1), re.M)
    return dict(pairs)


def test_the_server_names_every_goal_as_the_screens_do() -> None:
    ui = _ui_goal_names()
    assert ui, "no goal name was read"
    assert dict(GOAL_DISPLAY_NAMES) == ui


def test_a_sentence_names_the_goal_as_the_screens_do_while_records_keep_the_configured_name() -> None:
    from engine.doctor.goal_brief import brief_hash, load_goal_brief

    brief = load_goal_brief("win-back-campaign")
    assert (
        brief.goal_name == "Win-back Campaign"
    ), "records and the helper's prompts carry the configured name as before"
    assert brief.goal_label == "Win back lapsed customers", "a sentence a person reads says what they clicked"
    assert "goal_label" not in brief.model_dump(), "it is computed, so it is not a field and not in the hash"
    assert brief.brief_hash == brief_hash(brief)


def test_every_goal_the_screens_name_has_a_label_that_is_that_name() -> None:
    from engine.config import list_use_case_ids
    from engine.doctor.goal_brief import load_goal_brief

    existing = set(list_use_case_ids())
    named = [goal_id for goal_id in GOAL_DISPLAY_NAMES if goal_id in existing]
    assert len(named) >= 10, "most named goals have a use-case file"
    for goal_id in named:
        assert load_goal_brief(goal_id).goal_label == GOAL_DISPLAY_NAMES[goal_id], goal_id


def test_the_readiness_sentences_name_the_goal_the_person_clicked(config_root: Path) -> None:
    """A file with no outcome for "Win back lapsed customers" says exactly that, never "Win-back Campaign"."""
    from typing import Any, cast

    import pandas as pd

    from engine.config import load_use_case
    from engine.doctor.diagnose import LoadedFile, Offer, readiness

    config = load_use_case("win-back-campaign", config_root)
    frame = pd.DataFrame({"customer_id": ["a", "b", "c"], "spend": [1.0, 2.0, 3.0]})
    loaded = LoadedFile(upload_id="up-1", file_name="x.csv", frame=frame, profile=cast(Any, None))
    verdict = next(v for v in readiness([loaded], [Offer(config=config, stage="Retain")], config_root))
    assert verdict.name == "Win back lapsed customers"
    for sentence in (verdict.summary, verdict.why):
        assert "Win back lapsed customers" in sentence and "Win-back Campaign" not in sentence, sentence
