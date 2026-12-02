"""The goal fit judges what can be built: an event table fits a goal whose outcome it can define, counted
(`engine.doctor.buildable`), and the floors are checked on the table the goal would train on."""

from __future__ import annotations

import io
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from engine.config import load_use_case
from engine.doctor.buildable import buildable_outcome, compile_build, snapshot_for
from engine.doctor.diagnose import LoadedFile, Offer, readiness
from engine.stages.ingest import profile_dataset

GOAL = "retail-win-back"


def log(shoppers: int, days: int = 420, seed: int = 1) -> pd.DataFrame:
    """An order log: a row per order line, ISO dates, a quantity and a unit price."""
    rng = np.random.default_rng(seed)
    rows = []
    for shopper in range(shoppers):
        first = int(rng.integers(0, max(days - 60, 1)))
        for day in sorted({first, *map(int, rng.integers(first, days, size=int(rng.integers(1, 6))))}):
            rows.append(
                {
                    "customer_id": f"C{shopper}",
                    "order_date": (pd.Timestamp("2023-01-01") + pd.Timedelta(days=day)).strftime("%Y-%m-%d"),
                    "quantity": int(rng.integers(1, 5)),
                    "unit_price": round(float(rng.uniform(1, 30)), 2),
                }
            )
    return pd.DataFrame(rows)


def loaded(frame: pd.DataFrame, config_root: Path) -> LoadedFile:
    profile = profile_dataset(
        frame,
        load_use_case(GOAL, config_root),
        upload_id="u_log",
        file_name="orders.csv",
        file_format="csv",
        file_size_bytes=0,
        delimiter=",",
        encoding="utf-8",
        row_count=len(frame),
    )
    return LoadedFile(upload_id="u_log", file_name="orders.csv", frame=frame, profile=profile)


def test_the_snapshot_is_the_latest_month_end_whose_window_is_over() -> None:
    assert snapshot_for(date(2023, 1, 1), date(2024, 2, 29), 90) == date(2023, 11, 30)
    assert snapshot_for(date(2023, 1, 1), date(2023, 3, 1), 90) is None, "history shorter than the window"


def test_an_event_table_is_buildable_with_counted_facts(config_root: Path) -> None:
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([loaded(log(1_500), config_root)], config, config_root)
    assert found is not None and found.enough
    assert (found.entity_key, found.time_column) == ("customer_id", "order_date")
    assert (found.quantity_column, found.amount_column) == ("quantity", "unit_price")
    assert found.window_days == 90 and found.label_type == "event_presence"
    assert 1_000 <= found.active_before <= found.ids and 200 <= found.yes <= found.active_before


def test_a_goal_that_may_only_clean_is_not_offered_a_build(config_root: Path) -> None:
    config = load_use_case("targeted-advertisement", config_root)
    assert "reshape" not in {str(level) for level in config.agent.levels}  # it may not combine rows
    assert buildable_outcome([loaded(log(1_500), config_root)], config, config_root) is None


def test_the_floors_are_counted_on_the_table_the_goal_would_train_on(config_root: Path) -> None:
    config = load_use_case(GOAL, config_root)
    offer = Offer(config=config, stage="Win-back")
    (big,) = readiness([loaded(log(1_500), config_root)], [offer], config_root)
    assert big.status == "buildable" and big.reason_code == "BUILDABLE"
    assert big.customers == big.buildable.active_before and big.yes_count == big.buildable.yes  # type: ignore[union-attr]
    (small,) = readiness([loaded(log(300), config_root)], [offer], config_root)
    assert small.status == "too_small" and small.reason_code == "NOT_ENOUGH"
    assert "at least 1,000" in small.why and small.needs


def test_a_log_with_no_second_snapshot_to_follow_is_too_small_not_buildable(config_root: Path) -> None:
    config = load_use_case(GOAL, config_root)
    short = log(1_500, days=60)
    (verdict,) = readiness(
        [loaded(short, config_root)], [Offer(config=config, stage="Win-back")], config_root
    )
    assert verdict.status == "too_small" and "not longer than" in verdict.why


def test_a_date_column_the_plan_already_parsed_is_still_the_date(config_root: Path) -> None:
    """After an accepted 'read it as dates' fix the column is a real date type, which a number reading would take
    for a count of nanoseconds: the build must still be found on the file as the plan leaves it."""
    parsed = log(1_500).assign(order_date=lambda f: pd.to_datetime(f["order_date"]))
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([loaded(parsed, config_root)], config, config_root)
    assert found is not None and found.time_column == "order_date" and found.enough
    assert found.amount_column == "unit_price", "the date is not offered as an amount"


def test_a_freed_frames_verdict_is_never_handed_to_a_new_frame(config_root: Path) -> None:
    from engine.doctor.buildable import _events

    for _ in range(50):  # a freed frame's id is reused soon: the new event table must still read as events
        assert _events(pd.DataFrame({"x": [1, 2, 3]})) is None
        assert _events(pd.DataFrame(log(300).to_dict("list"))) is not None


def heavy_log(customers: int = 600, rows_each: int = 1_000) -> pd.DataFrame:
    """`customers` shoppers with `rows_each` order lines each, over 14 months: few customers, many rows."""
    rng = np.random.default_rng(7)
    days = rng.integers(0, 420, size=customers * rows_each)
    return pd.DataFrame(
        {
            "customer_id": np.repeat([f"C{i:04d}" for i in range(customers)], rows_each),
            "order_date": (pd.Timestamp("2023-01-01") + pd.to_timedelta(days, unit="D")).strftime("%Y-%m-%d"),
            "quantity": rng.integers(1, 5, size=customers * rows_each),
            "unit_price": np.round(rng.uniform(1, 30, size=customers * rows_each), 2),
        }
    )


def sampled(whole: pd.DataFrame, rows: int, config_root: Path, *, reader: bool = True) -> LoadedFile:
    """`whole` as the diagnosis holds a large file: a random sample of its rows, the file's row count, and (with
    `reader`) every row of the ID and date columns read back on demand, in chunks."""
    sample = whole.sample(n=rows, random_state=3).sort_index().reset_index(drop=True)
    plain = loaded(sample, config_root)

    def chunks(columns: Sequence[str]) -> Iterator[pd.DataFrame]:
        for start in range(0, len(whole), 100_000):
            yield whole.iloc[start : start + 100_000][list(columns)].astype(str)

    return replace(plain, file_rows=len(whole), column_chunks=chunks if reader else None)


def test_customers_are_counted_on_every_row_never_scaled_up_from_a_sample(config_root: Path) -> None:
    """600 customers with 1,000 rows each: a 50,000-row sample has nearly all 600, and scaling that by
    600,000 / 50,000 would claim 7,200 and a goal that fails after approval. The floor (1,000 rows) is a hard rule:
    the customers are counted exactly on all rows, so the goal is too small."""
    whole = heavy_log()
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([sampled(whole, 50_000, config_root)], config, config_root)
    assert found is not None and found.exact
    assert found.ids == 600 and found.active_before <= 600 and not found.enough
    assert found.file_rows == found.rows_read == 600_000
    (verdict,) = readiness(
        [sampled(whole, 50_000, config_root)], [Offer(config=config, stage="Win-back")], config_root
    )
    assert verdict.status == "too_small" and verdict.customers == found.active_before


def test_a_sample_counted_on_its_own_rows_matches_the_whole_file(config_root: Path) -> None:
    """The counts on a sample with the whole file's reader are those of the whole file read at once."""
    whole = log(3_000)
    config = load_use_case(GOAL, config_root)
    at_once = buildable_outcome([loaded(whole, config_root)], config, config_root)
    from_sample = buildable_outcome([sampled(whole, 2_000, config_root)], config, config_root)
    assert at_once is not None and from_sample is not None and from_sample.exact
    keep = ("ids", "active_before", "yes", "snapshot", "enough")
    assert {k: getattr(from_sample, k) for k in keep} == {k: getattr(at_once, k) for k in keep}
    assert [a.model_dump() for a in from_sample.audiences] == [a.model_dump() for a in at_once.audiences]


def test_with_no_reader_of_the_whole_file_a_sample_never_reaches_the_floors_by_scaling(
    config_root: Path,
) -> None:
    whole = heavy_log()
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([sampled(whole, 50_000, config_root, reader=False)], config, config_root)
    assert found is not None and not found.exact and not found.enough
    assert "Counted on 50,000 of 600,000 rows only." in found.sentence
    assert not any(a.enough for a in found.audiences if a.audience_id == "quiet"), "quiet needs every row"


def test_a_goal_with_a_narrower_audience_counts_both_readings(config_root: Path) -> None:
    """retail-win-back is for shoppers who have gone quiet (`configs/outcomes.yaml`: audience): the facts count both
    readings, by code, and the code never picks one."""
    frame = log(1_500)
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([loaded(frame, config_root)], config, config_root)
    assert found is not None and found.snapshot is not None
    active, quiet = found.audiences
    assert (active.audience_id, quiet.audience_id, quiet.quiet_days) == ("active", "quiet", 90)
    assert (active.customers, active.yes) == (found.active_before, found.yes)
    days = pd.to_datetime(frame["order_date"])
    cut = pd.Timestamp(found.snapshot)
    known = set(frame.loc[days <= cut, "customer_id"])
    recent = set(frame.loc[(days > cut - pd.Timedelta(days=90)) & (days <= cut), "customer_id"])
    later = set(frame.loc[(days > cut) & (days <= cut + pd.Timedelta(days=90)), "customer_id"])
    assert quiet.customers == len(known - recent) and quiet.yes == len((known - recent) & later)
    assert f"{quiet.customers:,}" in found.sentence and "yours to say" in found.sentence
    assert "gone quiet" in quiet.label


def test_the_quiet_build_keeps_only_the_quiet_customers(config_root: Path) -> None:
    from engine.agent.sql_step import MAX_COMPILED_SQL_CHARS, run_sql

    frame = log(1_500)
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([loaded(frame, config_root)], config, config_root)
    assert found is not None and found.snapshot is not None
    _active, quiet = found.audiences
    for audience, want in ((None, found.active_before), (quiet, quiet.customers)):
        sql, description = compile_build(found, config, "t_orders", audience)
        built = run_sql(
            sql, {"orders": frame}, output_name="t", as_of=found.snapshot, max_chars=MAX_COMPILED_SQL_CHARS
        ).frame
        assert len(built) == want
        assert int(built["reactivated"].sum()) == (found.yes if audience is None else quiet.yes)
    assert "no activity in the 90 days up to " in description and "snapshot" not in description


def test_a_goal_that_names_no_audience_is_counted_one_way(config_root: Path) -> None:
    from engine.config import config_root as root_of
    from engine.doctor.outcomes import load_outcome_catalogue

    named = {k for k, t in load_outcome_catalogue(root_of(config_root)).templates.items() if t.audience}
    assert named == {GOAL}, "only the goals whose configuration names a narrower audience"


@pytest.mark.parametrize("file_format", ["csv", "parquet"])
def test_the_whole_file_reader_reads_only_the_named_columns_over_every_row(
    tmp_path: Path, file_format: str
) -> None:
    from engine.doctor.sample_rows import column_chunks
    from engine.storage import LocalStorage

    storage = LocalStorage(tmp_path / "data")
    frame = pd.DataFrame(
        {"customer_id": [f"{i:06d}" for i in range(2_500)], "order_date": ["2024-01-02"] * 2_500, "x": 1}
    )
    buffer = io.BytesIO()
    if file_format == "csv":
        frame.to_csv(buffer, index=False)
    else:
        frame.to_parquet(buffer, index=False)
    storage.write_bytes(f"uploads/u/source.{file_format}", buffer.getvalue())
    read = column_chunks(
        storage,
        f"uploads/u/source.{file_format}",
        file_format=file_format,  # type: ignore[arg-type]
        delimiter="," if file_format == "csv" else None,
        encoding="utf-8",
        chunk_rows=1_000,
    )
    parts = list(read(["customer_id", "order_date"]))
    whole = pd.concat(parts, ignore_index=True)
    assert len(parts) == 3 and list(whole.columns) == ["customer_id", "order_date"]
    assert len(whole) == 2_500 and whole["customer_id"].iloc[7] == "000007", "an ID keeps its leading zeros"
    with pytest.raises(KeyError):
        list(read(["customer_id", "renamed"]))


def test_the_build_description_is_told_to_its_end_even_with_many_features(config_root: Path) -> None:
    """A description has a fixed room: a long list of features is shortened, never the outcome's sentence (it once
    stopped at "...came back in the 90 days after the")."""
    from engine.doctor.buildable import _DESCRIPTION_ROOM

    frame = log(1_500)
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([loaded(frame, config_root)], config, config_root)
    assert found is not None
    _sql, description = compile_build(found, config, "t_orders", found.audiences[1])
    assert len(description) <= _DESCRIPTION_ROOM
    assert description.endswith(f"days after {found.snapshot:%d %b %Y}, else 0.")
    assert "reactivated: 1 when the" in description


def _feature_names(found: Any, config: Any, audience: Any, config_root: Path) -> list[str]:
    from engine.agent.sql_step import MAX_COMPILED_SQL_CHARS, run_sql

    sql, _description = compile_build(found, config, "t_orders", audience)
    built = run_sql(
        sql, {"orders": log(1_500)}, output_name="t", as_of=found.snapshot, max_chars=MAX_COMPILED_SQL_CHARS
    ).frame
    return [c for c in built.columns if c not in ("customer_id", found.outcome_column)]


def test_the_quiet_build_makes_no_feature_over_a_window_the_audience_empties(config_root: Path) -> None:
    """Customers with no row in the last 90 days have 0 orders, spend and events in any window of 90 days or fewer:
    the quiet build measures longer windows instead, and the other audiences keep the 90 and 365 day ones."""
    import re

    from engine.doctor.buildable import feature_windows

    frame = log(1_500)
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([loaded(frame, config_root)], config, config_root)
    assert found is not None
    active, quiet = found.audiences
    assert quiet.quiet_days == 90 and feature_windows(90) == (180, 365) and feature_windows(None) == (90, 365)

    def windows(names: list[str]) -> set[int]:
        return {int(m.group(1)) for n in names if (m := re.search(r"_(\d+)d$", n))}

    for audience in (None, active):
        assert windows(_feature_names(found, config, audience, config_root)) == {90, 365}
    names = _feature_names(found, config, quiet, config_root)
    assert windows(names) == {180, 365} and all(w > 90 for w in windows(names))
    _sql, description = compile_build(found, config, "t_orders", quiet)
    assert all(name in description for name in names if name != "customer_id")
    # a different quiet period moves the windows with it (strictly longer, whatever it is)
    for days in (14, 30, 90, 180, 365):
        short, long = feature_windows(days)
        assert days < short < long


def invoice_lines(shoppers: int, seed: int = 3) -> pd.DataFrame:
    """An order log named like the UCI Online Retail file: camelCase names, several lines per invoice."""
    rng = np.random.default_rng(seed)
    rows, invoice = [], 500_000
    for shopper in range(shoppers):
        first = int(rng.integers(0, 360))
        for day in sorted({first, *map(int, rng.integers(first, 420, size=int(rng.integers(1, 5))))}):
            invoice += 1
            for _line in range(int(rng.integers(2, 9))):
                rows.append(
                    {
                        "InvoiceNo": str(invoice),
                        "StockCode": f"S{int(rng.integers(0, 40)):03d}",
                        "Quantity": int(rng.integers(1, 5)),
                        "InvoiceDate": (pd.Timestamp("2023-01-01") + pd.Timedelta(days=day)).strftime(
                            "%Y-%m-%d"
                        ),
                        "UnitPrice": round(float(rng.uniform(1, 30)), 2),
                        "CustomerID": str(12_000 + shopper),
                    }
                )
    return pd.DataFrame(rows)


def test_a_camel_case_invoice_number_is_read_as_the_order_of_each_line() -> None:
    from engine.doctor.tools_facts import _hint

    for name in ("InvoiceNo", "OrderID", "orderId", "TransactionNumber", "invoice_no", "Invoice No"):
        assert _hint(name) == "id", name
    for name in ("Country", "Description", "Quantity"):
        assert _hint(name) != "id", name


def test_orders_are_counted_as_invoices_not_as_invoice_lines(config_root: Path) -> None:
    """A single invoice of many lines is one order: `orders_*d` counts distinct invoice numbers."""
    from engine.agent.sql_step import MAX_COMPILED_SQL_CHARS, run_sql

    frame = invoice_lines(1_500)
    config = load_use_case(GOAL, config_root)
    found = buildable_outcome([loaded(frame, config_root)], config, config_root)
    assert found is not None and found.snapshot is not None
    assert (found.entity_key, found.order_column) == ("CustomerID", "InvoiceNo")
    sql, _description = compile_build(found, config, "t_orders", None)
    built = run_sql(
        sql, {"orders": frame}, output_name="t", as_of=found.snapshot, max_chars=MAX_COMPILED_SQL_CHARS
    ).frame
    days = pd.to_datetime(frame["InvoiceDate"])
    cut = pd.Timestamp(found.snapshot)
    longest = max((c for c in built.columns if c.startswith("orders_")), key=lambda c: int(c[7:-1]))
    window = int(longest[7:-1])
    seen = frame[(days <= cut) & (days > cut - pd.Timedelta(days=window))]
    want = seen.groupby("CustomerID")["InvoiceNo"].nunique()
    got = built.set_index("CustomerID")[longest]
    assert (got.index.astype(str).map(want).fillna(0).astype(int).to_numpy() == got.to_numpy()).all()
    assert int(got.max()) < int(seen.groupby("CustomerID").size().max()), "lines would count higher"


def test_an_id_column_still_names_the_customer_beside_a_text_column_named_for_customers() -> None:
    """`loyal_customer_band` repeats more than `card_no` and names customers, but it is a band, not an ID: the
    ID-like column wins."""
    from engine.doctor.buildable import _columns

    rng = np.random.default_rng(5)
    rows = []
    for card in range(300):
        band = ["gold", "silver", "bronze"][card % 3]
        for day in rng.integers(0, 400, size=int(rng.integers(2, 6))):
            rows.append(
                {
                    "card_no": f"{4000_0000 + card}",
                    "loyal_customer_band": band,
                    "txn_date": (pd.Timestamp("2023-01-01") + pd.Timedelta(days=int(day))).strftime(
                        "%Y-%m-%d"
                    ),
                    "amount": round(float(rng.uniform(10, 900)), 2),
                }
            )
    found = _columns(pd.DataFrame(rows))
    assert found is not None and found[0] == "card_no"
