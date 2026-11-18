"""The recipe engine (Plan G §6): check a recipe, then run it on a copy of the data.

The helper never edits a file. It proposes `RecipeStep`s; once the user approves them, this module
runs them - and only this module does. Three rules hold for every run:

* **Fixed order.** Parsing and tidying steps run first, then emptying placeholder codes, then
  combining rows (level 3), then derived columns, then drops, so the rows are combined from cleaned
  values, a derived column reads the combined ones, and a drop never removes something a later step
  needs. `check_recipe` refuses a recipe written in another order rather than silently re-sorting it.
* **Stateless.** Every step's output for a row depends only on that row and the step's parameters
  (DEC-1004), so the same recipe gives the same result on next month's file and nothing learnt from
  the test rows can leak into training. `combine_rows` is the one step that reads several rows: its
  output for an entity depends only on that entity's own rows and the step's frozen parameters
  (`engine.agent.reshape`), which keeps the same guarantee one level up; `keep_latest_per_id` (Plan O
  M238) is entity-wise the same way (`engine.agent.latest`).
* **Counted.** Every step reports how many values it changed and how many it could not convert, with
  masked examples. A step that fails on more than `max_failure_pct` of a column's non-empty values
  stops the run with `RECIPE_VALUES_UNCONVERTED`; a column the recipe needs and the file lacks stops
  it with `RECIPE_COLUMN_MISSING`. Nothing is guessed. A `drop_column` step needs nothing: a hidden
  column the file lacks is already hidden, so the step is skipped and its receipt says so.

The input frame is never modified; `run_recipe` works on a copy.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

import pandas as pd

from engine.agent.config import AgentLevel
from engine.agent.contracts import (
    RecipeReceipt,
    RecipeStep,
    RecipeStepKind,
    Refusal,
    StepReceipt,
    recipe_hash,
)
from engine.agent.currency_steps import (
    CURRENCY_MIXED,
    CurrencyStepError,
    check_convert_params,
    check_unit_param,
    convert_currency,
    foreign_values,
)
from engine.agent.formats import (
    ParseOutcome,
    map_booleans,
    normalise_texts,
    parse_dates,
    parse_excel_serial_dates,
    parse_numbers,
)
from engine.agent.key_steps import KeyMergeError, normalise_keys, rule_from_params
from engine.agent.latest import KeepLatestError, KeepLatestSpec, keep_latest_per_id
from engine.agent.placeholders import MAX_PLACEHOLDER_VALUES, set_missing
from engine.agent.reshape import CombineError, CombineSpec, LeakCheck, combine_rows
from engine.agent.sql_step import (
    MAX_COMPILED_SQL_CHARS,
    MAX_SQL_CHARS,
    THIS_TABLE,
    SqlStepError,
    aliases_of,
    check_sql,
    future_rows_moved,
    resolve_as_of_rule,
    run_sql,
    sql_params,
)
from engine.agent.unpivot import UnpivotError, UnpivotSpec, unpivot
from engine.agent.value_steps import (
    MAX_CORRECTIONS,
    MAX_MAPPINGS,
    MAX_MISSING_WORDS,
    REMOVE_OPERATORS,
    convert_units,
    correct_cells,
    fill_missing,
    map_values,
    remove_rows,
    set_missing_text,
    split_column,
    valid_range,
)
from engine.onboarding.transforms import TransformError, derive
from engine.utils.time import utc_now

__all__ = [
    "EXCEL_SERIAL_PARAMS",
    "STEP_PHASE",
    "RecipeError",
    "RecipeRun",
    "check_recipe",
    "derive_names",
    "run_recipe",
]

STEP_PHASE: Final[dict[RecipeStepKind, int]] = {
    # Plan L M156 (DEC-1562): a wide sheet is turned into rows before anything else, so every later step reads
    # the rows the person will see (one per customer per month) and `combine_rows` can combine them back. A
    # phase below every other keeps each saved recipe's order, and so its hash, exactly as it was.
    RecipeStepKind.UNPIVOT: -1,
    # Plan L (DEC-1530): the person's and the AI's text fixes come first, on the values as written, so a
    # corrected or emptied cell is what the parsers then read; a fill comes after every step that empties
    # cells, and rows are left out before they are combined. Only the order matters (the numbers moved,
    # as DEC-1220's did), so every recipe saved before orders and hashes exactly as it did.
    RecipeStepKind.CORRECT_CELLS: 0,
    RecipeStepKind.MAP_VALUES: 0,
    RecipeStepKind.SET_MISSING_TEXT: 0,
    RecipeStepKind.PARSE_NUMBER: 1,
    RecipeStepKind.PARSE_DATE: 1,
    RecipeStepKind.MAP_BOOLEAN: 1,
    RecipeStepKind.NORMALISE_TEXT: 1,
    RecipeStepKind.CONVERT_UNITS: 1,
    RecipeStepKind.SPLIT_COLUMN: 1,
    # Plan O M237 (DEC-1807 (b)): a key is tidied with the other values, before rows are left out or combined.
    RecipeStepKind.NORMALISE_KEY: 1,
    # Plan O M242 (DEC-1812 (c)): a conversion reads the values as written (`$12`, or `12` beside a `currency`
    # column) and comes before the `parse_number` that reads the rest in the column's one currency.
    RecipeStepKind.CONVERT_CURRENCY: 1,
    RecipeStepKind.SET_MISSING: 2,
    RecipeStepKind.VALID_RANGE: 2,
    RecipeStepKind.FILL_MISSING: 3,
    RecipeStepKind.REMOVE_ROWS: 3,
    RecipeStepKind.COMBINE_ROWS: 4,
    # Plan O M238 (DEC-1808 (b)): keeping each ID's latest row is the other way to one row per ID, so it sits
    # where combining does - after every value is fixed (its date is parsed), before columns are derived.
    RecipeStepKind.KEEP_LATEST_PER_ID: 4,
    RecipeStepKind.DERIVE: 5,
    RecipeStepKind.DROP_COLUMN: 6,
    RecipeStepKind.RENAME_COLUMN: 6,
    # A query reads the tables as the steps above left them and makes the table the file becomes, so it is last.
    RecipeStepKind.SQL_QUERY: 7,
}
"""Parse and tidy, then empty placeholder codes, then combine rows, then derive, then drop (Plan G §6.3,
M76, DEC-1220). Placeholders come after parsing, so a code written as text (`"99"`) is already a number,
and before combining, so a code is never added up or averaged into a combined column."""

_LEVEL_OF: Final[dict[RecipeStepKind, AgentLevel]] = {
    RecipeStepKind.DERIVE: AgentLevel.DERIVE,
    RecipeStepKind.COMBINE_ROWS: AgentLevel.RESHAPE,
    RecipeStepKind.UNPIVOT: AgentLevel.RESHAPE,
    RecipeStepKind.KEEP_LATEST_PER_ID: AgentLevel.RESHAPE,
    RecipeStepKind.SPLIT_COLUMN: AgentLevel.DERIVE,
    RecipeStepKind.REMOVE_ROWS: AgentLevel.DERIVE,
    RecipeStepKind.SQL_QUERY: AgentLevel.RESHAPE,
}
"""The level a step kind needs; every kind not listed is `clean`."""

SNAPSHOT_NAME: Final[str] = "snapshot_date"
"""The fixed name a derive expression uses for the row's snapshot date (onboarding's convention)."""

MAX_DERIVE_CHARS: Final[int] = 300
"""A derive expression is a short formula; a longer one is refused before it is parsed (M77)."""


class RecipeError(Exception):
    """A recipe that cannot run on this file. `code` is a validation code or a RECIPE_* code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        column: str | None = None,
        order: int | None = None,
        refusal: Refusal | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.refusal = refusal or Refusal(code, message)
        self.column = column
        self.order = order


@dataclass(frozen=True)
class RecipeRun:
    """The prepared copy and the receipt of what each step did."""

    frame: pd.DataFrame
    receipt: RecipeReceipt


def _derive_tree(expression: str) -> ast.Expression:
    """The parsed expression, refused when too long, unparseable, or repeating text.

    `engine.onboarding.transforms.derive` allows only names, literals, `+ - * /` and listed
    functions, so nothing can be imported or executed; what it does not stop is a formula that
    exhausts memory - `"x" * 999999999` - or nests deeply enough to overflow the parser. A recipe
    refuses both here, before anything runs (M77 hardening).
    """
    if len(expression) > MAX_DERIVE_CHARS:
        raise RecipeError("RECIPE_STEP_INVALID", f"A formula is at most {MAX_DERIVE_CHARS} characters long.")
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise RecipeError("RECIPE_STEP_INVALID", f"'{expression}' is not a valid expression.") from exc
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Mult)
            and any(
                isinstance(side, ast.Constant) and isinstance(side.value, str)
                for side in (node.left, node.right)
            )
        ):
            raise RecipeError("RECIPE_STEP_INVALID", "A formula may not repeat text.")
    return tree


def derive_names(expression: str) -> frozenset[str]:
    """Every name a derive expression reads (columns, `snapshot_date` and function names)."""
    tree = _derive_tree(expression)
    return frozenset(node.id for node in ast.walk(tree) if isinstance(node, ast.Name))


def _params(step: RecipeStep) -> dict[str, Any]:
    return dict(step.params)


def check_recipe(
    steps: Sequence[RecipeStep],
    *,
    columns: Sequence[str],
    primary_key: str | None,
    target: str | None,
    levels: Sequence[AgentLevel],
    snapshot_column: str | None = None,
) -> None:
    """Refuse a recipe that is out of order, above the allowed level, or unsafe for this file.

    `columns` are the file's columns. A step may not touch the primary key (scores are joined back
    on it) or the target (the engine reads the outcome itself), and a derived column may not read
    the target - that would hand the model the answer.
    """
    available = list(columns)
    file_columns = frozenset(columns)
    protected = {name for name in (primary_key, target) if name}
    phase = min(STEP_PHASE.values())
    combined = False
    unpivoted = False
    created: set[str] = set()
    for expected, step in enumerate(steps, start=1):
        if step.order != expected:
            raise RecipeError(
                "RECIPE_STEP_INVALID", "Steps must be numbered 1, 2, 3 … in order.", order=step.order
            )
        if STEP_PHASE[step.kind] < phase:
            raise RecipeError(
                "RECIPE_STEP_INVALID",
                "Steps run in a fixed order: fix values first, then empty placeholder values, then combine "
                "rows, then add new columns, then hide columns.",
                order=step.order,
            )
        phase = STEP_PHASE[step.kind]
        needed = _LEVEL_OF.get(step.kind, AgentLevel.CLEAN)
        if needed not in levels:
            raise RecipeError(
                "RECIPE_STEP_INVALID",
                f"This use case's helper may not use {step.kind.value} steps.",
                order=step.order,
            )
        if step.kind is RecipeStepKind.SQL_QUERY:
            _check_sql_step(step)
            continue
        if step.kind is RecipeStepKind.KEEP_LATEST_PER_ID:
            if combined:
                raise RecipeError(
                    "RECIPE_STEP_INVALID", "The rows can be made one per ID only once.", order=step.order
                )
            combined = True
            _check_keep_latest(step, available, primary_key=primary_key, target=target)
            continue
        if step.kind is RecipeStepKind.COMBINE_ROWS:
            if combined:
                raise RecipeError(
                    "RECIPE_STEP_INVALID", "The rows can be combined only once.", order=step.order
                )
            combined = True
            available = _check_combine(step, available, primary_key=primary_key, target=target)
            continue
        if step.kind is RecipeStepKind.UNPIVOT:
            if unpivoted:
                raise RecipeError(
                    "RECIPE_STEP_INVALID", "Columns can be turned into rows only once.", order=step.order
                )
            unpivoted = True
            available = _check_unpivot(step, available, primary_key=primary_key, target=target)
            continue
        if (
            step.column in protected
            and step.kind is not RecipeStepKind.DERIVE
            # Leaving out the rows whose ID begins "999" (test accounts) changes no ID: only the outcome is
            # never used to choose rows.
            and not (step.kind is RecipeStepKind.REMOVE_ROWS and step.column == primary_key != target)
        ):
            raise RecipeError(
                "RECIPE_STEP_INVALID",
                f"'{step.column}' is the ID or the outcome column, which the recipe never changes.",
                column=step.column,
                order=step.order,
            )
        _check_params(step)
        if step.kind is RecipeStepKind.DERIVE:
            names = derive_names(str(_params(step)["expression"]))
            if target and target in names:
                raise RecipeError(
                    "RECIPE_STEP_INVALID",
                    f"A new column may not be computed from the outcome column '{target}'.",
                    column=step.new_column,
                    order=step.order,
                )
            if SNAPSHOT_NAME in names and snapshot_column is None:
                raise RecipeError(
                    "RECIPE_STEP_INVALID",
                    "This file has no snapshot date, so a column measured from it cannot be computed.",
                    column=step.new_column,
                    order=step.order,
                )
            new = str(step.new_column)
            if new in available or new in created or new in protected:
                raise RecipeError(
                    "RECIPE_STEP_INVALID",
                    f"There is already a column called '{new}'.",
                    column=new,
                    order=step.order,
                )
            created.add(new)
            available.append(new)
        elif step.kind is RecipeStepKind.DROP_COLUMN and step.column not in file_columns:
            # Hiding a column the file does not have leaves nothing to hide: a column hidden at setup
            # (a leak, often unknown until after the outcome) need not be in a later scoring file.
            # A column the file has but an earlier step used up is still refused below.
            pass
        elif step.column not in available:
            raise RecipeError(
                "RECIPE_COLUMN_MISSING",
                f"The file has no column '{step.column}'.",
                column=step.column,
                order=step.order,
            )
        elif step.kind is RecipeStepKind.DROP_COLUMN:
            available.remove(step.column)
        elif step.kind is RecipeStepKind.CONVERT_CURRENCY and _rows_column(step) not in (None, *available):
            raise RecipeError(
                "RECIPE_COLUMN_MISSING",
                f"The file has no column '{_rows_column(step)}' to tell which rows are in "
                f"{_params(step)['from']}.",
                column=_rows_column(step),
                order=step.order,
            )
        elif step.kind is RecipeStepKind.CORRECT_CELLS and str(_params(step)["key_column"]) not in available:
            raise RecipeError(
                "RECIPE_COLUMN_MISSING",
                f"The file has no column '{_params(step)['key_column']}' to find the corrected rows by.",
                column=str(_params(step)["key_column"]),
                order=step.order,
            )
        elif step.kind is RecipeStepKind.RENAME_COLUMN:
            new = str(step.new_column)
            if new in available or new in protected:
                raise RecipeError(
                    "RECIPE_STEP_INVALID",
                    f"There is already a column called '{new}'.",
                    column=new,
                    order=step.order,
                )
            available[available.index(step.column)] = new
        elif step.new_column is not None:
            if step.new_column in available:
                raise RecipeError(
                    "RECIPE_STEP_INVALID",
                    f"There is already a column called '{step.new_column}'.",
                    column=step.new_column,
                    order=step.order,
                )
            available.append(step.new_column)
    _check_currency(steps)


def _check_sql_step(step: RecipeStep) -> None:
    """A `sql_query` step's parameters and query, refused before anything runs (`engine.agent.sql_step`)."""
    try:
        params = sql_params(_params(step))
        if step.column != params.output_name:
            raise SqlStepError("SQL_NOT_VALID", "A query step's column is the name of the table it makes.")
        if params.as_of_rule is not None and params.as_of_rule.table not in params.inputs:
            raise SqlStepError("SQL_NOT_VALID", "The as-of date rule reads a table the query does not read.")
        check_sql(
            params.sql,
            aliases_of(params.inputs),
            as_of=params.as_of or date.min,
            max_chars=MAX_COMPILED_SQL_CHARS if params.compiled else MAX_SQL_CHARS,
        )
    except SqlStepError as exc:
        raise RecipeError(exc.code, exc.message, order=step.order, refusal=exc.refusal) from exc


def _rows_column(step: RecipeStep) -> str | None:
    """The column a `convert_currency` step's `rows` names (it says which rows are in `from`), if any."""
    rows = _params(step).get("rows")
    return str(rows["column"]) if isinstance(rows, dict) else None


def _check_currency(steps: Sequence[RecipeStep]) -> None:
    """Plan O M242 (DEC-1812 (c)): one currency per money column at the end of the recipe.

    Every conversion of a column goes to the same currency and converts each source currency once; the
    `parse_number` that reads the column, when it names a `unit`, names the currency converted to; and a conversion
    of the values `marked` with a sign comes before the step that turns them into numbers (a number shows no sign).
    """
    conversions: dict[str, list[RecipeStep]] = {}
    parsed: set[str] = set()
    for step in steps:
        params = _params(step)
        if step.kind is RecipeStepKind.CONVERT_CURRENCY:
            earlier = conversions.setdefault(step.column, [])
            for other in earlier:
                before = _params(other)
                if before["to"] != params["to"]:
                    raise RecipeError(
                        "RECIPE_STEP_INVALID",
                        f"'{step.column}' is converted to {before['to']} and to {params['to']}; a column holds "
                        "one currency.",
                        column=step.column,
                        order=step.order,
                    )
                if before["from"] == params["from"]:
                    raise RecipeError(
                        "RECIPE_STEP_INVALID",
                        f"'{step.column}' is converted from {params['from']} twice.",
                        column=step.column,
                        order=step.order,
                    )
            if step.column in parsed and params.get("rows", "all") == "marked":
                raise RecipeError(
                    "RECIPE_STEP_INVALID",
                    f"The amounts of '{step.column}' marked {params['from']} must be converted before they are "
                    "read as numbers: a number no longer shows its currency sign.",
                    column=step.column,
                    order=step.order,
                )
            earlier.append(step)
        elif step.kind is RecipeStepKind.PARSE_NUMBER:
            parsed.add(step.column)
            unit = params.get("unit")
            for other in conversions.get(step.column, []):
                if unit is not None and unit != _params(other)["to"]:
                    raise RecipeError(
                        "RECIPE_STEP_INVALID",
                        f"'{step.column}' is converted to {_params(other)['to']} but read as {unit}.",
                        column=step.column,
                        order=step.order,
                    )


def _check_combine(
    step: RecipeStep, available: list[str], *, primary_key: str | None, target: str | None
) -> list[str]:
    """Refuse a combine keyed on another column or one that reads the outcome; return the columns
    after it."""
    if primary_key is not None and step.column != primary_key:
        raise RecipeError(
            "RECIPE_STEP_INVALID",
            f"Rows are combined per ID column '{primary_key}', not per '{step.column}'.",
            column=step.column,
            order=step.order,
        )
    try:
        spec = CombineSpec.from_params(step.column, _params(step))
    except CombineError as exc:
        raise RecipeError(exc.code, exc.message, column=exc.column, order=step.order) from exc
    if target is not None and (spec.outcome not in {None, target} or target in spec.reads):
        raise RecipeError(
            "RECIPE_STEP_INVALID",
            f"The outcome column '{target}' is read as the outcome only, never combined into a new column.",
            column=target,
            order=step.order,
        )
    for column in spec.reads:
        if column not in available:
            raise RecipeError(
                "RECIPE_COLUMN_MISSING",
                f"The file has no column '{column}'.",
                column=column,
                order=step.order,
            )
    return list(spec.output_columns(with_outcome=spec.outcome in available))


def _check_keep_latest(
    step: RecipeStep, available: list[str], *, primary_key: str | None, target: str | None
) -> None:
    """Refuse a keep-latest step keyed on another column than the ID, or one that chooses rows by the outcome
    (Plan O M238, DEC-1808 (b)). The step keeps every column, so the columns after it are the columns before.
    """
    if primary_key is not None and step.column != primary_key:
        raise RecipeError(
            "RECIPE_STEP_INVALID",
            f"The latest row is kept per ID column '{primary_key}', not per '{step.column}'.",
            column=step.column,
            order=step.order,
        )
    try:
        spec = KeepLatestSpec.from_params(step.column, _params(step))
    except KeepLatestError as exc:
        raise RecipeError(exc.code, exc.message, column=exc.column, order=step.order) from exc
    if target is not None and target in spec.reads:
        raise RecipeError(
            "RECIPE_STEP_INVALID",
            f"The outcome column '{target}' is never used to choose which rows are kept.",
            column=target,
            order=step.order,
        )
    for column in spec.reads:
        if column not in available:
            raise RecipeError(
                "RECIPE_COLUMN_MISSING",
                f"The file has no column '{column}'.",
                column=column,
                order=step.order,
            )


def _check_unpivot(
    step: RecipeStep, available: list[str], *, primary_key: str | None, target: str | None
) -> list[str]:
    """Refuse an unpivot keyed on another column, or one that turns the ID or the outcome into rows or
    drops the outcome; return the columns after it (Plan L M156, DEC-1561)."""
    if primary_key is not None and step.column != primary_key:
        raise RecipeError(
            "RECIPE_STEP_INVALID",
            f"Columns are turned into rows per ID column '{primary_key}', not per '{step.column}'.",
            column=step.column,
            order=step.order,
        )
    try:
        spec = UnpivotSpec.from_params(step.column, _params(step))
    except UnpivotError as exc:
        raise RecipeError(exc.code, exc.message, column=exc.column, order=step.order) from exc
    # An outcome a later query makes is not a column of the file yet: there is nothing to carry.
    if target is not None and target in available and spec.outcome != target:
        raise RecipeError(
            "RECIPE_STEP_INVALID",
            f"The outcome column '{target}' is carried to every row as the outcome, never turned into rows "
            "or left out.",
            column=target,
            order=step.order,
        )
    for column in spec.reads:
        if column not in available:
            raise RecipeError(
                "RECIPE_COLUMN_MISSING",
                f"The file has no column '{column}'.",
                column=column,
                order=step.order,
            )
    return list(spec.output_columns(with_outcome=spec.outcome in available))


EXCEL_SERIAL_PARAMS: Final[frozenset[str]] = frozenset({"excel_serial", "date_1904"})
"""`parse_date` parameters of Plan O M240 (DEC-1810 (d)). A recipe and the person's own edits accept them, but
the live chat's `propose_step` refuses them until the Data Quality Manager switch is on and M233's default-deny policy
rule for them exists (`engine.agent.loop`): a model must not gain a new proposable behaviour on the default path."""


STEP_PARAMETERS: Final[dict[RecipeStepKind, frozenset[str]]] = {
    RecipeStepKind.DROP_COLUMN: frozenset(),
    RecipeStepKind.PARSE_NUMBER: frozenset({"decimal", "percent_to_fraction", "indian_scale_words", "unit"}),
    RecipeStepKind.PARSE_DATE: frozenset({"dayfirst", "excel_serial", "date_1904"}),
    RecipeStepKind.MAP_BOOLEAN: frozenset({"true_values", "false_values"}),
    RecipeStepKind.NORMALISE_TEXT: frozenset({"strip", "merge"}),
    RecipeStepKind.SET_MISSING: frozenset({"values"}),
    RecipeStepKind.DERIVE: frozenset({"expression"}),
    RecipeStepKind.COMBINE_ROWS: frozenset(
        {"time_column", "snapshot_column", "dayfirst", "outcome", "features"}
    ),
    RecipeStepKind.MAP_VALUES: frozenset({"mapping"}),
    RecipeStepKind.SET_MISSING_TEXT: frozenset({"values"}),
    RecipeStepKind.CONVERT_UNITS: frozenset({"units", "bare"}),
    RecipeStepKind.CORRECT_CELLS: frozenset({"key_column", "cells"}),
    RecipeStepKind.SPLIT_COLUMN: frozenset({"separator", "part"}),
    RecipeStepKind.VALID_RANGE: frozenset({"minimum", "maximum"}),
    RecipeStepKind.FILL_MISSING: frozenset({"value"}),
    RecipeStepKind.REMOVE_ROWS: frozenset({"operator", "values"}),
    RecipeStepKind.RENAME_COLUMN: frozenset(),
    RecipeStepKind.NORMALISE_KEY: frozenset({"prefix", "zeros", "case", "spaces", "phone"}),
    RecipeStepKind.CONVERT_CURRENCY: frozenset(
        {"from", "to", "rate", "rate_date", "source", "rows", "decimal", "indian_scale_words"}
    ),
}
"""The parameters each kind of step takes (the prompts list them from here; a parameter not here is refused)."""


def _check_params(step: RecipeStep) -> None:
    params = _params(step)
    kind = step.kind

    def refuse(what: str) -> RecipeError:
        return RecipeError(
            "RECIPE_STEP_INVALID", f"Step {step.order} ({kind.value}): {what}", order=step.order
        )

    allowed = STEP_PARAMETERS
    unknown = set(params) - allowed[kind]
    if unknown:
        raise refuse(f"unknown parameter {sorted(unknown)[0]!r}")
    if kind is RecipeStepKind.PARSE_NUMBER and params.get("decimal", ".") not in {".", ","}:
        raise refuse("decimal must be '.' or ','")
    if kind is RecipeStepKind.PARSE_NUMBER and not isinstance(params.get("indian_scale_words", False), bool):
        raise refuse("indian_scale_words is true or false")  # Plan O M241
    if kind is RecipeStepKind.PARSE_NUMBER:
        check_unit_param(params, refuse)  # Plan O M242
    if kind is RecipeStepKind.CONVERT_CURRENCY:
        check_convert_params(params, refuse)  # Plan O M242
    if kind is RecipeStepKind.PARSE_DATE:
        # Plan O M240 (DEC-1810 (d)): `excel_serial` reads Excel's day numbers, where no day/month order exists.
        serial = params.get("excel_serial", False)
        if not isinstance(serial, bool) or not isinstance(params.get("date_1904", False), bool):
            raise refuse("excel_serial and date_1904 are true or false")
        if "date_1904" in params and not serial:
            raise refuse("date_1904 only applies to excel_serial dates")
        if serial:
            if "dayfirst" in params:
                raise refuse("Excel day numbers have no day/month order; leave dayfirst out")
        elif not isinstance(params.get("dayfirst"), bool):
            raise refuse("the day/month order must be decided (dayfirst true or false)")
    if kind is RecipeStepKind.MAP_BOOLEAN:
        true_values, false_values = params.get("true_values"), params.get("false_values")
        if not (
            isinstance(true_values, list) and true_values and isinstance(false_values, list) and false_values
        ):
            raise refuse("list the spellings of yes and of no")
        if {str(v).strip().casefold() for v in true_values} & {
            str(v).strip().casefold() for v in false_values
        }:
            raise refuse("a spelling cannot mean both yes and no")
    if kind is RecipeStepKind.NORMALISE_TEXT:
        merge = params.get("merge", {})
        if not isinstance(merge, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in merge.items()
        ):
            raise refuse("merge must map spellings to spellings")
    if kind is RecipeStepKind.SET_MISSING:
        values = params.get("values")
        if not (
            isinstance(values, list)
            and 0 < len(values) <= MAX_PLACEHOLDER_VALUES
            and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values
            )
        ):
            raise refuse(f"list 1 to {MAX_PLACEHOLDER_VALUES} numbers to treat as missing")
    if kind is RecipeStepKind.DERIVE and not isinstance(params.get("expression"), str):
        raise refuse("a new column needs an expression")
    _check_plan_l_params(kind, params, refuse)
    if kind is RecipeStepKind.NORMALISE_KEY:
        _check_normalise_key(params, refuse)


def _check_normalise_key(params: dict[str, Any], refuse: Callable[[str], RecipeError]) -> None:
    """Plan O M237 (DEC-1807 (b)): a frozen rule that changes something; the switches are true or false."""
    if any(name != "prefix" and not isinstance(value, bool) for name, value in params.items()):
        raise refuse("zeros, case, spaces and phone are true or false")
    if "prefix" in params and not isinstance(params["prefix"], str):
        raise refuse("the prefix is text")
    try:
        rule = rule_from_params(params)
    except ValueError as exc:
        raise refuse("the rule is a prefix, zeros, case, spaces or phone, and phone stands alone") from exc
    if rule.changes_nothing:
        raise refuse("say how the IDs are to be written: a prefix, zeros, case, spaces or phone")


_STATISTIC_WORDS: Final[frozenset[str]] = frozenset(
    {"mean", "median", "average", "avg", "mode", "most common"}
)
"""A fill value spelled like a statistic is refused: it would read as one and be a word (DEC-1530)."""


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_plan_l_params(
    kind: RecipeStepKind, params: dict[str, Any], refuse: Callable[[str], RecipeError]
) -> None:
    """The parameters of Plan L's step kinds (DEC-1530): bounded, frozen, nothing learnt from the file."""
    if kind is RecipeStepKind.MAP_VALUES:
        mapping = params.get("mapping")
        if not (
            isinstance(mapping, dict)
            and 0 < len(mapping) <= MAX_MAPPINGS
            and all(isinstance(k, str) and isinstance(v, str) for k, v in mapping.items())
        ):
            raise refuse(f"mapping must map 1 to {MAX_MAPPINGS} spellings to spellings")
    if kind is RecipeStepKind.SET_MISSING_TEXT:
        values = params.get("values")
        if not (
            isinstance(values, list)
            and 0 < len(values) <= MAX_MISSING_WORDS
            and all(isinstance(v, str) and v.strip() for v in values)
        ):
            raise refuse(f"list 1 to {MAX_MISSING_WORDS} words to treat as empty")
    if kind is RecipeStepKind.CONVERT_UNITS:
        units = params.get("units")
        if not (
            isinstance(units, dict)
            and 0 < len(units) <= 20
            and all(isinstance(k, str) and k.strip() and _number(v) and v > 0 for k, v in units.items())
        ):
            raise refuse("units must map 1 to 20 unit names to positive factors")
        if params.get("bare", "fail") not in {"fail", "as_target"}:
            raise refuse("bare must be 'fail' or 'as_target'")
    if kind is RecipeStepKind.CORRECT_CELLS:
        cells = params.get("cells")
        if not isinstance(params.get("key_column"), str):
            raise refuse("name the ID column the corrected rows are found by")
        if not (
            isinstance(cells, list)
            and 0 < len(cells) <= MAX_CORRECTIONS
            and all(isinstance(c, dict) and set(c) == {"key", "old", "new"} for c in cells)
        ):
            raise refuse(f"list 1 to {MAX_CORRECTIONS} corrections, each with key, old and new")
    if kind is RecipeStepKind.SPLIT_COLUMN:
        separator, part = params.get("separator"), params.get("part")
        if not (isinstance(separator, str) and 0 < len(separator) <= 5):
            raise refuse("the separator is 1 to 5 characters")
        if not (isinstance(part, int) and not isinstance(part, bool) and -10 <= part < 10):
            raise refuse("part is a whole number from -10 to 9")
    if kind is RecipeStepKind.VALID_RANGE:
        low, high = params.get("minimum"), params.get("maximum")
        if (low is None and high is None) or not all(v is None or _number(v) for v in (low, high)):
            raise refuse("give a minimum, a maximum or both, as numbers")
        if low is not None and high is not None and low > high:
            raise refuse("the minimum is above the maximum")
    if kind is RecipeStepKind.FILL_MISSING:
        value = params.get("value")
        statistic = isinstance(value, str) and value.strip().casefold() in _STATISTIC_WORDS
        if statistic or not (_number(value) or (isinstance(value, str) and 0 < len(value) <= 100)):
            raise refuse("fill with one number or one short text; never a statistic of the file")
    if kind is RecipeStepKind.REMOVE_ROWS:
        operator, values = params.get("operator"), params.get("values", [])
        if operator not in REMOVE_OPERATORS:
            raise refuse(f"operator must be one of {sorted(REMOVE_OPERATORS)}")
        if not isinstance(values, list) or len(values) > 50:
            raise refuse("values is a list of at most 50")
        if operator != "is_empty" and not values:
            raise refuse("say which values the rows to leave out hold")
        if operator in {"before", "after"}:
            try:
                pd.Timestamp(str(values[0]))
            except (ValueError, TypeError) as exc:
                raise refuse("before and after need a date") from exc


def _check_unit(series: pd.Series[Any], step: RecipeStep, unit: str) -> None:
    """Plan O M242: a money column read in `unit` holds no amount in another currency, or the run stops."""
    count, examples = foreign_values(series, unit)
    if count:
        raise RecipeError(
            CURRENCY_MIXED,
            f"{count} values in '{step.column}' name a currency other than {unit} (for example "
            f"{', '.join(examples)}). Amounts in different currencies are never added together: say which rows "
            "are in which currency, or convert them at a rate you give.",
            column=step.column,
            order=step.order,
        )


def _later_sources(steps: Sequence[RecipeStep], step: RecipeStep) -> frozenset[str]:
    """The currencies later `convert_currency` steps convert on `step`'s column: a partial conversion may leave
    those rows as written, since a later step takes them (review fix, DEC-1812 (c))."""
    return frozenset(
        str(_params(other)["from"])
        for other in steps
        if other.order > step.order
        and other.kind is RecipeStepKind.CONVERT_CURRENCY
        and other.column == step.column
    )


def _convert(frame: pd.DataFrame, step: RecipeStep, pending: frozenset[str]) -> ParseOutcome:
    """Plan O M242: a `convert_currency` step on its column (and the column its `rows` names).

    A partial conversion guards itself: a row it leaves as written that names a currency other than `to` (or one a
    later step converts, `pending`) stops with `CURRENCY_MIXED` - whatever the `parse_number` after it says.
    """
    params = _params(step)
    column = _rows_column(step)
    try:
        return convert_currency(
            frame[step.column],
            source_code=str(params["from"]),
            rate=float(params["rate"]),
            rows=params.get("rows", "all"),
            selector=frame[column] if column is not None else None,
            decimal=str(params.get("decimal", ".")),
            indian_scale_words=bool(params.get("indian_scale_words", False)),
            target=str(params["to"]),
            pending=pending,
        )
    except CurrencyStepError as exc:
        raise RecipeError(exc.code, exc.message, column=step.column, order=step.order) from exc


def _normalise(step: RecipeStep, series: pd.Series[Any], params: Mapping[str, Any]) -> ParseOutcome:
    """The `normalise_key` step, refused when it would make different IDs the same ID (G4)."""
    try:
        return normalise_keys(series, rule_from_params(dict(params)))
    except KeyMergeError as exc:
        shown = f" (for example {exc.examples[0]} and {exc.examples[1]})" if exc.examples else ""
        raise RecipeError(
            "KEY_RULE_MERGES_IDS",
            f"Tidying the IDs in '{step.column}' this way would make {exc.merged:,} different IDs the same "
            f"ID{shown}. Customers would be mixed up, so it is not done.",
            column=step.column,
            order=step.order,
        ) from exc


def _apply(
    frame: pd.DataFrame,
    step: RecipeStep,
    snapshot_column: str | None,
    pending: frozenset[str] = frozenset(),
) -> ParseOutcome:
    params = _params(step)
    series = frame[step.column] if step.kind is not RecipeStepKind.DERIVE else None
    if step.kind is RecipeStepKind.PARSE_NUMBER and "unit" in params:
        _check_unit(_series(series), step, str(params["unit"]))
    runners: dict[RecipeStepKind, Callable[[], ParseOutcome]] = {
        RecipeStepKind.PARSE_NUMBER: lambda: parse_numbers(
            _series(series),
            decimal=str(params.get("decimal", ".")),
            percent_to_fraction=bool(params.get("percent_to_fraction", True)),
            indian_scale_words=bool(params.get("indian_scale_words", False)),
        ),
        RecipeStepKind.PARSE_DATE: lambda: (
            parse_excel_serial_dates(_series(series), date_1904=bool(params.get("date_1904", False)))
            if params.get("excel_serial")
            else parse_dates(_series(series), dayfirst=bool(params["dayfirst"]))
        ),
        RecipeStepKind.MAP_BOOLEAN: lambda: map_booleans(
            _series(series),
            true_values=[str(v) for v in params["true_values"]],
            false_values=[str(v) for v in params["false_values"]],
        ),
        RecipeStepKind.NORMALISE_TEXT: lambda: normalise_texts(
            _series(series),
            merge={str(k): str(v) for k, v in dict(params.get("merge", {})).items()},
            strip=bool(params.get("strip", True)),
        ),
        RecipeStepKind.SET_MISSING: lambda: set_missing(
            _series(series), values=[float(v) for v in params["values"]]
        ),
        RecipeStepKind.DERIVE: lambda: _derive(frame, str(params["expression"]), snapshot_column, step),
        RecipeStepKind.MAP_VALUES: lambda: map_values(
            _series(series), mapping={str(k): str(v) for k, v in dict(params["mapping"]).items()}
        ),
        RecipeStepKind.SET_MISSING_TEXT: lambda: set_missing_text(
            _series(series), values=[str(v) for v in params["values"]]
        ),
        RecipeStepKind.CONVERT_UNITS: lambda: convert_units(
            _series(series),
            units={str(k): float(v) for k, v in dict(params["units"]).items()},
            bare=str(params.get("bare", "fail")),
        ),
        RecipeStepKind.CORRECT_CELLS: lambda: correct_cells(
            _series(series), frame[str(params["key_column"])], cells=list(params["cells"])
        ),
        RecipeStepKind.SPLIT_COLUMN: lambda: split_column(
            _series(series), separator=str(params["separator"]), part=int(params["part"])
        ),
        RecipeStepKind.VALID_RANGE: lambda: valid_range(
            _series(series), minimum=params.get("minimum"), maximum=params.get("maximum")
        ),
        RecipeStepKind.FILL_MISSING: lambda: fill_missing(_series(series), value=params["value"]),
        RecipeStepKind.NORMALISE_KEY: lambda: _normalise(step, _series(series), params),
        RecipeStepKind.CONVERT_CURRENCY: lambda: _convert(frame, step, pending),
    }
    return runners[step.kind]()


def _series(series: pd.Series[Any] | None) -> pd.Series[Any]:
    if series is None:  # pragma: no cover - only derive passes None, and derive does not call this
        raise RecipeError("RECIPE_STEP_INVALID", "This step reads no column.")
    return series


def _derive(
    frame: pd.DataFrame, expression: str, snapshot_column: str | None, step: RecipeStep
) -> ParseOutcome:
    work = frame
    snapshot = snapshot_column
    if snapshot is None:
        # `derive` binds `snapshot_date` to a column it requires; `check_recipe` has already refused any
        # expression that reads it, so an empty stand-in is never read.
        snapshot = "__recipe_no_snapshot__"
        work = frame.assign(**{snapshot: pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns]")})
    try:
        values = derive(work, expression, snapshot_column=snapshot)
    except TransformError as exc:
        raise RecipeError(
            "RECIPE_STEP_INVALID", exc.message, column=step.new_column, order=step.order
        ) from exc
    except (TypeError, ValueError, ArithmeticError, RecursionError, MemoryError) as exc:
        # e.g. text minus a number: the formula does not fit this file's values. A coded refusal,
        # never a 500 in the middle of Approve or of a scoring run.
        raise RecipeError(
            "RECIPE_STEP_INVALID",
            f"The formula for '{step.new_column}' cannot be computed on these values.",
            column=step.new_column,
            order=step.order,
        ) from exc
    return ParseOutcome(values=values, changed=int(values.notna().sum()), failed=0, failed_examples=())


def _run_sql_step(
    step: RecipeStep,
    work: pd.DataFrame,
    tables: Mapping[str, pd.DataFrame] | None,
    as_of: date | None,
    *,
    primary_key: str | None,
    target: str | None,
    leak_check: LeakCheck | None = None,
    outcome_open: bool = False,
) -> tuple[pd.DataFrame, StepReceipt]:
    """The table a `sql_query` step makes, and its receipt (rows read from each table, rows written).

    The as-of date is the run's own, else the step's rule worked out on this run's files, else the date frozen in
    the step. On a training file (`leak_check` full) the table is built again without the rows dated after it and
    must not change (the future-data check of onboarding ruling R1, for a table made by a query). With no outcome
    column named, every column is checked, unless `outcome_open` (the outcome is not decided yet): then the one
    column a query that reads the future builds the outcome in may move, and two are a leak."""
    params = sql_params(_params(step))
    read: dict[str, pd.DataFrame] = {}
    for name in params.inputs:
        # The file being prepared is read as it stands now, after the steps before this one - under `this`, or under
        # the name the query was tried with (`this_table`). Any other name must be a table the run was given.
        frame = work if name in (THIS_TABLE, params.this_table) else (tables or {}).get(name)
        if frame is None:
            raise RecipeError(
                "SQL_INPUT_MISSING",
                f"The query reads the table '{name}', which this run does not have.",
                column=name,
                order=step.order,
            )
        read[name] = frame
    if target and any(c.lower() == target.lower() for c in params.feature_reads):
        raise RecipeError(
            "FEATURE_READS_OUTCOME",
            "A feature may not read the outcome column: the model would be handed the answer.",
            order=step.order,
        )
    try:
        used = as_of
        rule = params.as_of_rule
        if used is None and rule is not None:
            source = read.get(rule.table)
            if source is None or rule.column not in source.columns:
                raise SqlStepError(
                    "SQL_INPUT_MISSING",
                    f"The as-of date reads '{rule.column}' of '{rule.table}', which is not there.",
                )
            used = resolve_as_of_rule(rule, source[rule.column])
        used = used or params.as_of
        cap = MAX_COMPILED_SQL_CHARS if params.compiled else MAX_SQL_CHARS
        run = run_sql(params.sql, read, output_name=params.output_name, as_of=used, max_chars=cap)
        # A query that builds the outcome from later rows (`reads_future`) is let off for the outcome column only:
        # every other column must still be what was known on the as-of date.
        moved = (
            future_rows_moved(
                params.sql,
                read,
                output_name=params.output_name,
                as_of=used,
                ignore=(target,) if params.reads_future and target else (),
                one_outcome=params.reads_future and not target and outcome_open,
                event_column=params.leak_column,
                max_chars=cap,
            )
            if leak_check == "full" and used is not None
            else None
        )
    except SqlStepError as exc:
        raise RecipeError(exc.code, exc.message, order=step.order, refusal=exc.refusal) from exc
    if moved:
        raise RecipeError(
            "FUTURE_EVENTS_LEAKED",
            f"The query's table changed in {moved:,} rows when the rows dated after {used} were left out of "
            "its inputs, so it uses what was not known on that date and could contain the answer.",
            order=step.order,
        )
    for role in (primary_key, target):
        if role and role not in run.frame.columns:
            raise RecipeError(
                "RECIPE_STEP_INVALID",
                f"The query's table has no column '{role}': the ID and the outcome column stay in the table.",
                column=role,
                order=step.order,
            )
    receipt = StepReceipt(
        order=step.order,
        kind=step.kind,
        column=step.column,
        rows=sum(run.receipt.rows_in.values()),
        changed=run.receipt.rows_out,
        failed=0,
        note=run.receipt.sentence,
    )
    return run.frame, receipt


def run_recipe(
    frame: pd.DataFrame,
    steps: Sequence[RecipeStep],
    *,
    upload_id: str,
    primary_key: str | None,
    target: str | None,
    levels: Sequence[AgentLevel],
    max_failure_pct: float,
    snapshot_column: str | None = None,
    derived_upload_id: str | None = None,
    leak_check: LeakCheck | None = None,
    outcome_open: bool = False,
    clock: Callable[[], datetime] = utc_now,
    tables: Mapping[str, pd.DataFrame] | None = None,
    as_of: date | None = None,
    observe: Callable[[RecipeStep, pd.DataFrame, pd.DataFrame], None] | None = None,
) -> RecipeRun:
    """Check, then run, `steps` on a copy of `frame`. Raises `RecipeError` instead of guessing.

    `tables` are the other tables of the case (name -> frame) a `sql_query` step may read besides `frame`
    (which it reads as `this`); `as_of` is the date it gets as `$as_of`, else the one frozen in the step.

    `leak_check` is the future-data check a `combine_rows` step runs after combining: `full` on a
    training file (the recipe's first build, onboarding ruling R1), `narrow` on a scoring file, and
    none on a preview. `outcome_open` is for a plan whose outcome column is not decided yet (see
    :func:`_run_sql_step`). A `keep_latest_per_id` step runs its point-in-time check under the same value
    (Plan O M238, DEC-1808).

    `observe(step, before, after)` is called after each step with copies of the table it read and the table it
    made (`engine.doctor.guards` counts its receipts from them); it cannot change either.
    """
    check_recipe(
        steps,
        columns=[str(c) for c in frame.columns],
        primary_key=primary_key,
        target=target,
        levels=levels,
        snapshot_column=snapshot_column,
    )
    work = frame.copy()
    receipts: list[StepReceipt] = []
    seen: tuple[RecipeStep, pd.DataFrame] | None = None
    for step in steps:
        if observe is not None:
            snapshot = work.copy()  # what the last step made is what this one reads: one copy serves both
            if seen is not None:
                observe(seen[0], seen[1], snapshot)
            seen = (step, snapshot)
        if step.kind is RecipeStepKind.DROP_COLUMN:
            absent = step.column not in work.columns
            receipts.append(
                StepReceipt(
                    order=step.order,
                    kind=step.kind,
                    column=step.column,
                    rows=len(work),
                    changed=0,
                    failed=0,
                    skipped=absent,
                )
            )
            if not absent:
                work = work.drop(columns=[step.column])
            continue
        if step.kind is RecipeStepKind.REMOVE_ROWS:
            params = _params(step)
            keep = remove_rows(
                work[step.column], operator=str(params["operator"]), values=list(params.get("values", []))
            )
            removed = int((~keep).sum())
            receipts.append(
                StepReceipt(
                    order=step.order,
                    kind=step.kind,
                    column=step.column,
                    rows=len(work),
                    changed=removed,
                    failed=0,
                )
            )
            work = work[keep.to_numpy()]
            continue
        if step.kind is RecipeStepKind.RENAME_COLUMN:
            receipts.append(
                StepReceipt(
                    order=step.order,
                    kind=step.kind,
                    column=step.column,
                    rows=len(work),
                    changed=len(work),
                    failed=0,
                )
            )
            work = work.rename(columns={step.column: str(step.new_column)})
            continue
        if step.kind is RecipeStepKind.UNPIVOT:
            try:
                rows = unpivot(work, key=step.column, params=_params(step), max_failure_pct=max_failure_pct)
            except UnpivotError as exc:
                raise RecipeError(exc.code, exc.message, column=exc.column, order=step.order) from exc
            receipts.append(
                StepReceipt(
                    order=step.order,
                    kind=step.kind,
                    column=step.column,
                    rows=rows.rows_in,
                    changed=rows.rows_out,
                    failed=rows.failed,
                    examples_failed=rows.failed_examples,
                )
            )
            work = rows.frame
            continue
        if step.kind is RecipeStepKind.SQL_QUERY:
            work, sql_receipt = _run_sql_step(
                step,
                work,
                tables,
                as_of,
                primary_key=primary_key,
                target=target,
                leak_check=leak_check,
                outcome_open=outcome_open,
            )
            receipts.append(sql_receipt)
            # a later query may read this one's table by its name (a query over a table another query built)
            tables = {**(tables or {}), sql_params(_params(step)).output_name: work}
            continue
        if step.kind is RecipeStepKind.KEEP_LATEST_PER_ID:
            try:
                latest = keep_latest_per_id(
                    work,
                    key=step.column,
                    params=_params(step),
                    max_failure_pct=max_failure_pct,
                    leak_check=leak_check,
                )
            except KeepLatestError as exc:
                raise RecipeError(exc.code, exc.message, column=exc.column, order=step.order) from exc
            receipts.append(
                StepReceipt(
                    order=step.order,
                    kind=step.kind,
                    column=step.column,
                    rows=latest.rows_in,
                    changed=latest.rows_in - latest.rows_out,
                    failed=latest.failed,
                    leak_check=latest.leak_check,
                    note=latest.note,
                )
            )
            work = latest.frame
            continue
        if step.kind is RecipeStepKind.COMBINE_ROWS:
            try:
                combined = combine_rows(
                    work,
                    key=step.column,
                    params=_params(step),
                    max_failure_pct=max_failure_pct,
                    leak_check=leak_check,
                )
            except CombineError as exc:
                raise RecipeError(exc.code, exc.message, column=exc.column, order=step.order) from exc
            receipts.append(
                StepReceipt(
                    order=step.order,
                    kind=step.kind,
                    column=step.column,
                    rows=combined.rows_in,
                    changed=combined.entities,
                    failed=combined.failed,
                    leak_check=combined.leak_check,
                )
            )
            work = combined.frame
            continue
        try:
            outcome = _apply(
                work,
                step,
                snapshot_column,
                _later_sources(steps, step) if step.kind is RecipeStepKind.CONVERT_CURRENCY else frozenset(),
            )
        except (TypeError, ValueError) as exc:
            # A parser tripping over a column type it was not written for (a category column, an
            # unexpected object): a coded refusal naming the step, never a 500 at Approve or scoring.
            raise RecipeError(
                "RECIPE_STEP_INVALID",
                f"Step {step.order} ({step.kind.value}) cannot run on the values in '{step.column}'.",
                column=step.column,
                order=step.order,
            ) from exc
        if step.kind not in (RecipeStepKind.DERIVE, RecipeStepKind.CORRECT_CELLS):
            # A correction that no longer applies (the customer left, the value was fixed at source) is
            # counted on the receipt but never stops a run: the person's other corrections still hold.
            non_empty = int(work[step.column].notna().sum())
            if non_empty and outcome.failed / non_empty * 100.0 > max_failure_pct:
                raise RecipeError(
                    "RECIPE_VALUES_UNCONVERTED",
                    f"{outcome.failed} of {non_empty} values in '{step.column}' could not be converted "
                    f"({outcome.failed / non_empty:.1%}), more than the {max_failure_pct:g}% limit.",
                    column=step.column,
                    order=step.order,
                )
        work[step.new_column or step.column] = outcome.values
        receipts.append(
            StepReceipt(
                order=step.order,
                kind=step.kind,
                column=step.column,
                rows=len(work),
                changed=outcome.changed,
                failed=outcome.failed,
                examples_failed=outcome.failed_examples,
            )
        )
    if observe is not None and seen is not None:
        observe(seen[0], seen[1], work.copy())
    receipt = RecipeReceipt(
        recipe_hash=recipe_hash(tuple(steps)),
        upload_id=upload_id,
        derived_upload_id=derived_upload_id,
        rows_in=len(frame),
        rows_out=len(work),
        columns_in=len(frame.columns),
        columns_out=len(work.columns),
        steps=tuple(receipts),
        created_at=clock(),
    )
    return RecipeRun(frame=work, receipt=receipt)
