"""Pass 1: a typed goal becomes a structured draft, and ready-made goals that fit are offered first.

Rule-based on purpose for the v1 prototype: the same words always give the same draft, a person can see why, and no
customer data or words leave the installation. The draft only ever holds values from fixed options, so whatever it
becomes on the review card is something the engine can run.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Final, Literal

from pydantic import Field

from engine.config import StrictBase

Outcome = Literal["happens", "does_not_happen"]

#: The windows a draft may use, in days. The review card offers the same list.
WINDOWS: Final[tuple[int, ...]] = (30, 60, 90, 120, 180)
#: "Who is included" look-backs, in days; `None` = every customer with any order before the snapshot.
LOOKBACKS: Final[tuple[int, ...]] = (30, 60, 90, 180, 365)

DEFAULT_WINDOW: Final[int] = 60
DEFAULT_ABSENCE_LOOKBACK: Final[int] = 90

#: What the customer does, as the words name it -> how the sentence says it.
ACTIONS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("buy", ("buy", "bought", "purchase", "order", "shop", "spend")),
    ("come back", ("come back", "return", "reactivat", "re-engage", "buy again", "order again")),
    ("be active", ("log in", "login", "visit", "use ", "using", "active", "engage")),
    ("pay", ("pay", "payment")),
    ("renew", ("renew", "subscription")),
)

_ABSENCE_CUES: Final[tuple[str, ...]] = (
    "won't",
    "wont",
    "will not",
    "not ",
    "no longer",
    "stop",
    "quit",
    "go quiet",
    "goes quiet",
    "inactive",
    "leave",
    "churn",
    "lapse",
    "drop off",
    "don't",
    "doesn't",
)
_RETURN_CUES: Final[tuple[str, ...]] = (
    "come back",
    "return",
    "reactivat",
    "buy again",
    "order again",
    "win back",
)

_UNITS: Final[dict[str, int]] = {"day": 1, "week": 7, "month": 30, "quarter": 90, "year": 365}
_NUMBER_WORDS: Final[dict[str, int]] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "nine": 9,
    "twelve": 12,
}
_SPAN = r"(?:(\d+|a|an|one|two|three|four|five|six|nine|twelve)\s*)?(day|week|month|quarter|year)s?\b"


#: The first words of each note about a default, so an edit on the review card can drop the note it answers.
WINDOW_NOTE: Final[str] = "No time window was given"
LOOKBACK_NOTE: Final[str] = "To stop doing something"
EVERYONE_NOTE: Final[str] = "Everyone who bought before is included"


class GoalDraft(StrictBase):
    """A goal in the engine's terms, every field from a fixed option."""

    text: str = Field(description="What the person typed.")
    outcome: Outcome = Field(description="The customer does the action in the window, or does not.")
    action: str = Field(
        description="What the customer does, as the sentence says it (buy, come back, be active...)."
    )
    window_days: int = Field(description="The window after the snapshot the outcome is read in.")
    lookback_days: int | None = Field(
        description="Who is included: an order in this many days before the snapshot; None = everyone."
    )
    name: str = Field(description="A short name for the goal.")
    sentence: str = Field(description="The one sentence the person approves.")
    notes: tuple[str, ...] = Field(default=(), description="What was assumed, in plain words.")


class GoalMatch(StrictBase):
    """A ready-made goal that fits the words."""

    id: str
    name: str
    score: float
    why: str


def _span_days(number: str | None, unit: str) -> int:
    """ "3 months" -> 90; "next month" (no number) -> 30."""
    value = 1 if number is None else int(number) if number.isdigit() else _NUMBER_WORDS.get(number, 1)
    return value * _UNITS[unit]


def _nearest(value: int, options: Sequence[int]) -> int:
    return min(options, key=lambda option: (abs(option - value), option))


def _action_of(text: str) -> str:
    for action, cues in ACTIONS:
        if any(cue in text for cue in cues):
            return action
    return "buy"


def _who_phrase(action: str, lookback_days: int | None) -> str:
    did = {
        "buy": "bought",
        "come back": "bought",
        "be active": "were active",
        "pay": "paid",
        "renew": "renewed",
    }.get(action, "bought")
    return f"{did} in the last {lookback_days} days" if lookback_days else f"{did} at least once"


def render_sentence(outcome: Outcome, action: str, window_days: int, lookback_days: int | None) -> str:
    """The sentence on the review card: what is predicted, for whom, in which window."""
    who = _who_phrase(action, lookback_days)
    will = "will" if outcome == "happens" else "won't"
    verb = "buy again" if action == "come back" else action
    return f"Predict customers who {who} and {will} {verb} in the next {window_days} days."


def render_name(outcome: Outcome, action: str, window_days: int) -> str:
    verb = "buy again" if action == "come back" else action
    return f"Customers who {'will' if outcome == 'happens' else 'won’t'} {verb} in {window_days} days"


def draft_goal(text: str) -> GoalDraft:
    """Pass 1: the words alone. Unclear parts take the defaults, and `notes` says which."""
    raw = " ".join(text.split())
    low = f" {raw.lower()} "
    notes: list[str] = []
    returning = any(cue in low for cue in _RETURN_CUES)
    action = "come back" if returning else _action_of(low)
    if not returning and not any(cue in low for _, cues in ACTIONS for cue in cues):
        notes.append(
            "We could not tell what customers should do from your words, so it assumes buying. "
            "Check the sentence above before you approve it, or describe the goal again."
        )
    outcome: Outcome = (
        "happens" if returning or not any(cue in low for cue in _ABSENCE_CUES) else "does_not_happen"
    )

    window_match = re.search(r"(?:next|within|in the next|in|over)\s+(?:the\s+)?" + _SPAN, low)
    if window_match:
        window = _nearest(_span_days(window_match.group(1), window_match.group(2)), WINDOWS)
    else:
        window = DEFAULT_WINDOW
        notes.append(f"No time window was given, so it uses the next {window} days.")

    lookback_match = re.search(r"(?:last|past|previous)\s+" + _SPAN, low)
    lookback: int | None
    if lookback_match:
        lookback = _nearest(_span_days(lookback_match.group(1), lookback_match.group(2)), LOOKBACKS)
    elif outcome == "does_not_happen":
        lookback = DEFAULT_ABSENCE_LOOKBACK
        notes.append(
            f"To stop doing something a customer must have done it recently: it includes customers active in the last {lookback} days."
        )
    else:
        lookback = None
    if returning and lookback is None:
        notes.append(
            "Everyone who bought before is included. This version cannot yet limit the goal to customers who have "
            "stopped; the ready-made win-back goal does that."
        )
    return GoalDraft(
        text=raw,
        outcome=outcome,
        action=action,
        window_days=window,
        lookback_days=lookback,
        name=render_name(outcome, action, window),
        sentence=render_sentence(outcome, action, window, lookback),
        notes=tuple(notes),
    )


def redraft(
    draft: GoalDraft, *, window_days: int | None = None, lookback_days: int | Literal["keep"] | None = "keep"
) -> GoalDraft:
    """The same draft with a window or look-back changed on the review card (only to the offered options)."""
    window = draft.window_days if window_days is None else _nearest(window_days, WINDOWS)
    lookback = (
        draft.lookback_days
        if lookback_days == "keep"
        else (None if lookback_days is None else _nearest(lookback_days, LOOKBACKS))
    )
    # a note about a default no longer applies once the person has chosen that value on the card
    notes = tuple(
        note
        for note in draft.notes
        if not (window_days is not None and note.startswith(WINDOW_NOTE))
        and not (lookback_days != "keep" and note.startswith(LOOKBACK_NOTE))
        and not (lookback is not None and note.startswith(EVERYONE_NOTE))
    )
    return draft.model_copy(
        update={
            "window_days": window,
            "lookback_days": lookback,
            "name": render_name(draft.outcome, draft.action, window),
            "sentence": render_sentence(draft.outcome, draft.action, window, lookback),
            "notes": notes,
        }
    )


# --- ready-made goals that already fit ------------------------------------------------------------------------------

_WORD = re.compile(r"[a-z]+")
_STOP: Final[frozenset[str]] = frozenset(
    [
        "a",
        "an",
        "the",
        "to",
        "of",
        "in",
        "on",
        "for",
        "and",
        "or",
        "who",
        "will",
        "be",
        "is",
        "are",
        "that",
        "this",
        "my",
        "our",
        "their",
        "them",
        "customers",
        "customer",
        "likely",
        "find",
        "get",
        "each",
        "next",
        "last",
        "days",
        "day",
        "month",
        "months",
        "week",
        "weeks",
        "with",
        "by",
        "from",
        "at",
        "as",
        "it",
        "they",
        "want",
    ]
)
#: Words that mean the same thing for matching ("leave" and "churn"); each maps to one stem.
_SYNONYMS: Final[dict[str, str]] = {
    "churn": "leave",
    "cancel": "leave",
    "quit": "leave",
    "leaving": "leave",
    "lapsed": "lapse",
    "inactive": "lapse",
    "stopped": "lapse",
    "return": "back",
    "reactivate": "back",
    "win": "back",
    "purchase": "buy",
    "bought": "buy",
    "order": "buy",
    "convert": "buy",
    "email": "mail",
    "e": "mail",
    "late": "pay",
    "payment": "pay",
    "time": "time",
    "hour": "time",
    "channel": "channel",
    "sms": "channel",
    "whatsapp": "channel",
}


def _terms(text: str) -> set[str]:
    words = (_SYNONYMS.get(w, w) for w in _WORD.findall(text.lower()))
    return {w for w in words if w not in _STOP and len(w) > 2}


def match_ready_made(
    text: str, goals: Iterable[tuple[str, str, str]], *, limit: int = 2
) -> tuple[GoalMatch, ...]:
    """Ready-made goals whose name and description share the words' meaning, best first.

    `goals` = (id, plain name, description). A match needs two shared terms, or one when the words are short; the
    words that matched are the `why`.
    """
    asked = _terms(text)
    if not asked:
        return ()
    found: list[GoalMatch] = []
    for goal_id, name, description in goals:
        shared = asked & (_terms(name) | _terms(description))
        if not shared:
            continue
        needed = 1 if len(asked) <= 2 else 2
        if len(shared) < needed:
            continue
        score = round(len(shared) / len(asked), 2)
        found.append(GoalMatch(id=goal_id, name=name, score=score, why=", ".join(sorted(shared))))
    found.sort(key=lambda m: (-m.score, m.name))
    return tuple(found[:limit])
