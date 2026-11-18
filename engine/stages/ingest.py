"""Ingest stage (M2): read the uploaded table once and profile it.

What this module guarantees
---------------------------
*One pass.* :func:`read_upload` opens the upload once, decodes it once and iterates it in chunks.
Rows above the profiling cap are parsed, counted, folded into the fingerprint and discarded, so
``DatasetProfile.row_count`` is **exact** on the upload path while memory stays bounded by one
chunk. The only path that reads a file twice is the encoding retry of step 8 below, bounded by the
four candidate codecs.

*Nothing fabricated* (plan §13.3). A number in the profile is measured or it is ``None``. The one
estimated quantity in the module - the row count of a caller-bounded preview read - is flagged by
``ReadResult.row_count_estimated`` and is never taken by ``POST /uploads``.

*No data value ever leaves the column it came from* (plan §13.7). ``log_stage`` is the only logging
call that carries numbers, PII detectors return detector *names* and never matched values, and every
surface that would otherwise show a PII column's content - ``sample_values``, ``top_categories`` and
``preview_rows`` - carries :data:`REDACTED` instead. A free-text column that merely *mentions* a
contact (a phone number typed into a complaint) is shown on the same surfaces with each mention
replaced by a marker such as ``[REDACTED:phone]``, and records the kinds it found in
``free_text_pii_kinds`` (DEC-095); the detectors themselves are :mod:`engine.pii` (DEC-092).

*Bad data is never an exception.* Only a genuinely unreadable *file* raises :class:`IngestError`;
everything about the data's fitness for training is a ``ValidationCheck`` raised by the validate
stage.

Type inference is an ordered table (:func:`infer_column_type`) whose order *is* the mixed-column
resolution rule; in particular the numeric branch is tried before the datetime branch, so a column of
digit strings can never be read as a date.

Heavy libraries (pandas, pyarrow) are imported inside the function bodies, never at module level:
``import engine`` stays fast and ``tests/integration/test_engine_imports.py`` enforces it.
"""

from __future__ import annotations

import atexit
import csv
import hashlib
import io
import math
import os
import re
import threading
from collections import deque
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import PurePosixPath
from time import perf_counter
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, cast

from engine import pii
from engine.config import ColumnType, ProblemType
from engine.content_cache import ContentCache, content_digest, frame_digest
from engine.contracts import CategoryCount, ColumnProfile, DatasetFingerprint, DatasetProfile
from engine.pii import PiiDetector
from engine.utils.logging import get_logger, log_stage
from engine.utils.text import humanise_count
from engine.utils.time import utc_now

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from concurrent.futures import Future, ProcessPoolExecutor

    import pandas as pd

    from engine.config import UseCaseConfig
    from engine.storage import Storage

__all__ = [
    "CHUNK_ROWS",
    "DEFAULT_ID_LIKE_PATTERN",
    "DEFAULT_PROFILE_ROW_CAP",
    "ENCODINGS",
    "FINGERPRINT_ALGORITHM",
    "FINGERPRINT_PREFIX",
    "NAME_MIN_DISTINCT_RATIO",
    "PII_DETECTORS",
    "PREVIEW_ROWS",
    "REDACTED",
    "SAMPLE_VALUES",
    "TOP_CATEGORIES",
    "TOP_CATEGORIES_MAX_DISTINCT",
    "ColumnStats",
    "IngestError",
    "PiiDetector",
    "ReadResult",
    "SampleResult",
    "canonical_chunk_bytes",
    "dataset_fingerprint",
    "detect_encoding",
    "detect_pii",
    "detect_problem_type",
    "exact_column_stats",
    "file_format_for",
    "fingerprint_columns",
    "infer_column_type",
    "ingest_detail",
    "is_key_like_name",
    "is_leading_zero_cell",
    "key_like_columns",
    "leading_zero_columns",
    "primary_key_candidates",
    "profile_column",
    "profile_dataset",
    "profile_row_cap",
    "read_sample",
    "read_table",
    "read_upload",
    "schema_digest_line",
    "sniff_delimiter",
    "target_candidate",
    "time_column_candidates",
]

_LOG = get_logger(__name__)


# ---------------------------------------------------------------------------
# 1.1 Module constants
# ---------------------------------------------------------------------------
CHUNK_ROWS: Final[int] = 100_000
"""Rows per streaming chunk; one pass over the file, constant memory above the cap."""

DEFAULT_PROFILE_ROW_CAP: Final[int] = 2_000_000
"""Fallback when `config.validation.profile_row_cap` is absent (DEC-049)."""

SNIFF_BYTES: Final[int] = 65_536
"""Bytes of the head used for BOM, encoding and delimiter detection."""

CANDIDATE_DELIMITERS: Final[str] = ",;\t|"
ENCODINGS: Final[tuple[str, ...]] = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
"""Fallback order (DEC-050). A UTF-16/32 BOM prepends the matching codec instead."""

PREVIEW_ROWS: Final[int] = 5
SAMPLE_VALUES: Final[int] = 5
TOP_CATEGORIES: Final[int] = 10
TOP_CATEGORIES_MAX_DISTINCT: Final[int] = 10
"""Any column with at most this many distinct values gets exact counts, whatever its type (DEC-051)."""

ID_DISTINCT_RATIO: Final[float] = 0.99
ID_MIN_ROWS: Final[int] = 20
NUMERIC_PARSE_RATE: Final[float] = 0.99
DATETIME_PARSE_RATE: Final[float] = 0.95
TEXT_MEAN_LENGTH: Final[float] = 50.0
PII_SAMPLE_VALUES: Final[int] = pii.PII_SAMPLE_VALUES
REDACTED: Final[str] = "[REDACTED]"
MAX_CELL_CHARS: Final[int] = 200
"""Longest stringified cell any profile surface carries; longer values end in an ellipsis."""

BOOL_TRUE_TOKENS: Final[frozenset[str]] = frozenset({"true", "t", "yes", "y", "1"})
BOOL_FALSE_TOKENS: Final[frozenset[str]] = frozenset({"false", "f", "no", "n", "0"})
BOOL_TOKENS: Final[frozenset[str]] = BOOL_TRUE_TOKENS | BOOL_FALSE_TOKENS

CSV_SUFFIXES: Final[frozenset[str]] = frozenset({".csv", ".tsv", ".txt"})
PARQUET_SUFFIXES: Final[frozenset[str]] = frozenset({".parquet", ".pq"})

DEFAULT_ID_LIKE_PATTERN: Final[str] = r"(^id$|_id$|^id_|_key$|customer|cust)"
"""Used when the catalog carries no `column_name_patterns.id_like` (DEC-053; prototype `bindDetail`)."""

_NUMERIC_TYPES: Final[frozenset[ColumnType]] = frozenset(
    {ColumnType.INTEGER, ColumnType.FLOAT, ColumnType.BOOLEAN}
)
_CATEGORICAL_TYPES: Final[frozenset[ColumnType]] = frozenset(
    {ColumnType.STRING, ColumnType.TEXT, ColumnType.BOOLEAN}
)
_TEMPORAL_TYPES: Final[frozenset[ColumnType]] = frozenset({ColumnType.DATE, ColumnType.DATETIME})
_ID_LIKE_TYPES: Final[frozenset[ColumnType]] = frozenset(
    {ColumnType.STRING, ColumnType.TEXT, ColumnType.INTEGER}
)

# --- fingerprint (§1.12) ---------------------------------------------------
FINGERPRINT_VERSION: Final[str] = "v1"
FINGERPRINT_PREFIX: Final[str] = "sha256:v1:"
FINGERPRINT_ALGORITHM: Final[str] = "sha256:v1"
"""`DatasetFingerprint.algorithm`: the digest *and* the scheme version, so v2 is never ambiguous."""

FINGERPRINT_HEADER: Final[bytes] = b"marketing-ai/fingerprint/v1\n"
"""Domain separator: a fingerprint can never collide with a bare file hash."""

FINGERPRINT_FLOAT_FORMAT: Final[str] = "%.17g"
FINGERPRINT_DATE_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%S.%f"


# ---------------------------------------------------------------------------
# 1.2 IngestError
# ---------------------------------------------------------------------------
class IngestError(Exception):
    """The file cannot be read at all. Bad *data* is never this - it is a ValidationCheck."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


_UNREADABLE_MESSAGE: Final[str] = (
    "The file could not be read as {format}. Check that it is a valid {format} file."
)


# ---------------------------------------------------------------------------
# The pyarrow boundary
# ---------------------------------------------------------------------------
# `pyarrow` ships `py.typed` but `pyarrow.parquet.ParquetFile` is itself unannotated, so every call
# into it is a `no-untyped-call` under `mypy --strict`. Rather than silence that at each call site,
# the surface this module uses is declared once as a Protocol and acquired through one boundary
# function; everything downstream of `_open_parquet` is fully typed. (Adding `pyarrow.*` to the
# pyproject mypy overrides would be the other fix; that file belongs to another owner.)
class _ParquetBatch(Protocol):
    def to_pandas(self) -> pd.DataFrame: ...


class _ParquetMetadata(Protocol):
    @property
    def num_rows(self) -> int: ...


class _ParquetSchema(Protocol):
    @property
    def names(self) -> list[str]: ...

    def empty_table(self) -> _ParquetBatch: ...


class _ParquetReader(Protocol):
    @property
    def metadata(self) -> _ParquetMetadata: ...

    @property
    def schema_arrow(self) -> _ParquetSchema: ...

    def iter_batches(
        self, *, batch_size: int, columns: Sequence[str] | None = None
    ) -> Iterator[_ParquetBatch]: ...


def _open_parquet(storage: Storage, key: str) -> _ParquetReader:
    """`pq.ParquetFile` over the key's real path - `local_path` is the documented escape hatch."""
    import pyarrow.parquet

    factory: Any = pyarrow.parquet.ParquetFile
    return cast("_ParquetReader", factory(storage.local_path(key)))


# ---------------------------------------------------------------------------
# 1.3 Reading
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ReadResult:
    """One read of an upload: the profiled rows, how they were read, and how many the file holds."""

    frame: pd.DataFrame
    file_format: Literal["csv", "parquet"]
    delimiter: str | None
    encoding: str
    row_count: int
    row_count_estimated: bool
    truncated: bool
    fingerprint: DatasetFingerprint | None = None
    """Covers every row of the file, including rows above the cap; `None` on a bounded preview read."""
    text_columns: tuple[str, ...] = ()
    """The columns read as text because of `keep_leading_zeros` or `text_columns` (Plan O M240); empty by default."""
    all_rows: pd.DataFrame | None = None
    """Every row of the file, when the caller asked for them with `keep_all_rows`; else `None`.

    `frame` and `fingerprint` are unchanged by asking: they are still exactly what the same read
    returns without it. This exists for the onboarding build, which needs both a profile of a source
    (made from the capped rows, like any profile) and every row of it (to aggregate), and used to
    read each file twice to get them - the second pass re-parsing and re-fingerprinting the whole
    file for a frame the first pass had already had in its hands (docs/PERFORMANCE.md).
    """


def file_format_for(key: str) -> Literal["csv", "parquet"]:
    """Map a storage key's suffix to the format it is read as, case-insensitively."""
    suffix = PurePosixPath(key).suffix.lower()
    if suffix in CSV_SUFFIXES:
        return "csv"
    if suffix in PARQUET_SUFFIXES:
        return "parquet"
    raise IngestError("UPLOAD_UNSUPPORTED_FORMAT", "Only CSV and Parquet files can be uploaded.")


def _decode_head(head: bytes, codec: str) -> str | None:
    """`head` decoded strictly by `codec`, or `None`.

    A head cut at `SNIFF_BYTES` can end inside a multi-byte character, which is not evidence that
    the codec is wrong, so a full-size head is retried without its last four bytes.
    """
    payloads = (head, head[:-4]) if len(head) >= SNIFF_BYTES else (head,)
    for payload in payloads:
        try:
            return payload.decode(codec)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def detect_encoding(head: bytes) -> tuple[str, ...]:
    """The encodings to try for this head, best first; the last one never fails to decode."""
    if head.startswith(b"\xef\xbb\xbf"):
        candidates = ("utf-8-sig", *ENCODINGS[1:])
    elif head.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        candidates = ("utf-32", *ENCODINGS)
    elif head.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates = ("utf-16", *ENCODINGS)
    else:
        candidates = ENCODINGS
    kept = tuple(codec for codec in candidates if _decode_head(head, codec) is not None)
    fallback = ENCODINGS[-1]
    if not kept:
        return (fallback,)
    return kept if kept[-1] == fallback else (*kept, fallback)


def _complete_lines(text: str) -> str:
    """`text` with a BOM stripped and any partial trailing line dropped."""
    body = text.lstrip("﻿")
    cut = body.rfind("\n")
    return body if cut < 0 else body[: cut + 1]


def sniff_delimiter(head_text: str) -> str:
    """The CSV delimiter of `head_text`, falling back to a field-count vote and then to a comma."""
    try:
        return csv.Sniffer().sniff(head_text, delimiters=CANDIDATE_DELIMITERS).delimiter
    except csv.Error:
        pass
    lines = [line for line in head_text.splitlines() if line.strip()][:10]
    best = ","
    best_score = 0
    for candidate in CANDIDATE_DELIMITERS:
        counts = [len(record) for record in csv.reader(lines, delimiter=candidate)]
        if not counts or len(set(counts)) != 1 or counts[0] <= 1:
            continue
        if counts[0] > best_score:
            best, best_score = candidate, counts[0]
    return best


def _header_fields(head_text: str, delimiter: str) -> tuple[str, ...]:
    """The header record of `head_text`, quote-aware, each field stripped."""
    for record in csv.reader(io.StringIO(head_text), delimiter=delimiter):
        return tuple(field.strip() for field in record)
    return ()


def _check_header(fields: Sequence[str]) -> None:
    """Raise when the header is unusable: no names at all, or a repeated name."""
    if not any(field for field in fields):
        raise IngestError("UPLOAD_NO_COLUMNS", "The first row of the file does not contain column names.")
    seen: set[str] = set()
    for field in fields:
        if field and field in seen:
            raise IngestError(
                "UPLOAD_DUPLICATE_COLUMNS",
                f"The header repeats the column name '{field}'. Every column needs a distinct name.",
            )
        seen.add(field)


def _estimate_rows(head_text: str, delimiter: str, *, size: int, encoding: str) -> int:
    """Rows in the whole file, extrapolated from the complete data rows of the head."""
    body = _complete_lines(head_text)
    records = list(csv.reader(io.StringIO(body), delimiter=delimiter))
    if len(records) <= 1:
        return max(len(records) - 1, 0)
    header_line = body[: body.find("\n") + 1]
    head_bytes = len(body.encode(encoding, errors="replace"))
    header_bytes = len(header_line.encode(encoding, errors="replace"))
    data_bytes = head_bytes - header_bytes
    if data_bytes <= 0:
        return 0
    return round((size - header_bytes) * (len(records) - 1) / data_bytes)


_LEADING_ZERO_RE: Final[re.Pattern[str]] = re.compile(r"^0[0-9]+$")
"""A digit string that starts with a zero and is longer than one character: `0000123`, `007`, never `0` or `0.5`."""


_KEY_LIKE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i:(?:^|[^A-Za-z0-9])(?:id|code|account|phone|mobile|zip|postcode))$|[a-z](?:Id|Code)$"
)
"""A column named like a key: `id`, `customer_id`, `Customer ID`, `customerId`, `promo_code`, `phone`, `zip`.

The name ends in the word, so `paid` and `valid` are not keys. `pin` is left to M241's India-ID detection."""


def is_leading_zero_cell(cell: str) -> bool:
    """True for a digit string that starts with a zero (`007`, `000101`): an ID, postcode or phone, never a number."""
    return _LEADING_ZERO_RE.match(cell.strip()) is not None


def is_key_like_name(name: str) -> bool:
    """True when a column's name says it holds an ID, a code, an account, a phone or a postcode."""
    return _KEY_LIKE_RE.search(name.strip()) is not None


def key_like_columns(head_text: str, delimiter: str) -> tuple[str, ...]:
    """The columns of `head_text` whose name says they hold an ID, a code, an account, a phone or a postcode."""
    reader = csv.reader(io.StringIO(head_text), delimiter=delimiter, skipinitialspace=True)
    header = next(reader, None) or []
    return tuple(name for name in header if name and _KEY_LIKE_RE.search(name.strip()))


def leading_zero_columns(head_text: str, delimiter: str) -> tuple[str, ...]:
    """The columns of `head_text` that hold a digit string with a leading zero, in header order.

    A number never starts with a zero, so such a cell is an ID, a postcode, a phone number or a code, and
    reading it as a number would drop the zeros. The names are the header record's, as pandas reads it.
    """
    reader = csv.reader(io.StringIO(head_text), delimiter=delimiter, skipinitialspace=True)
    header = next(reader, None)
    if not header:
        return ()
    found: set[int] = set()
    for record in reader:
        for index, cell in enumerate(record[: len(header)]):
            if index not in found and _LEADING_ZERO_RE.match(cell.strip()):
                found.add(index)
        if len(found) == len(header):
            break
    return tuple(header[index] for index in sorted(found) if header[index])


def _text_dtypes(
    head_text: str, delimiter: str, *, keep_leading_zeros: bool, text_columns: tuple[str, ...]
) -> dict[str, type[str]]:
    """The `dtype` map for columns that must be read as text; empty when nothing asks for any (DEC-1810 (c))."""
    if not keep_leading_zeros and not text_columns:
        return {}
    reader = csv.reader(io.StringIO(head_text), delimiter=delimiter, skipinitialspace=True)
    header = [name for name in (next(reader, None) or []) if name]
    wanted = set(text_columns)
    if keep_leading_zeros:
        # A zero can first show up past the head that was sniffed, so a column named like a key is text too.
        wanted.update(leading_zero_columns(head_text, delimiter))
        wanted.update(key_like_columns(head_text, delimiter))
    return {name: str for name in header if name in wanted or name.strip() in wanted}


def profile_row_cap(config: UseCaseConfig) -> int:
    """`config.validation.profile_row_cap` when the config carries one, else the module default."""
    configured: object = getattr(config.validation, "profile_row_cap", None)
    if isinstance(configured, int) and not isinstance(configured, bool) and configured > 0:
        return configured
    return DEFAULT_PROFILE_ROW_CAP


def read_upload(
    storage: Storage,
    key: str,
    *,
    file_format: Literal["csv", "parquet"] | None = None,
    max_rows: int | None = None,
    row_cap: int = DEFAULT_PROFILE_ROW_CAP,
    chunk_rows: int = CHUNK_ROWS,
    keep_all_rows: bool = False,
    keep_leading_zeros: bool = False,
    text_columns: Sequence[str] = (),
) -> ReadResult:
    """Read `key` once: the profiled rows, the exact row count and the dataset fingerprint.

    `max_rows` asks for a cheap bounded preview instead: the tail is not read, so the row count is
    extrapolated (`row_count_estimated`) and no fingerprint is computed. `POST /uploads` never uses
    that path.

    `keep_all_rows` also returns every row of the file as `ReadResult.all_rows`, from the same pass;
    it is ignored on a bounded preview, which by definition does not read them all.

    `keep_leading_zeros` and `text_columns` are Plan O's leading-zero-safe read (M240, DEC-1810 (c)); both
    are off by default, so a read without them is exactly what it always was. A CSV is read in chunks, each
    typed on its own, so an ID such as `0000123` is the number 123 by the time it is a cell. With
    `text_columns` the named columns are read as text; with `keep_leading_zeros` every column whose first
    64 KB holds a digit string with a leading zero (`0000123`, `007`), and every column named like a key
    (`customer_id`, `promo_code`, `phone`, `zip`; a zero may first appear after those 64 KB), is read as
    text too. Other columns are typed as before. `ReadResult.text_columns` names the columns read as text,
    so a caller can record how the file was read and replay it the same way. A Parquet file is typed
    already and ignores both.
    """
    resolved = file_format if file_format is not None else file_format_for(key)
    if storage.size_bytes(key) == 0:
        raise IngestError("UPLOAD_EMPTY", "The file is empty.")
    keep = keep_all_rows and max_rows is None

    def read() -> ReadResult:
        if resolved == "parquet":
            return _read_parquet(
                storage, key, max_rows=max_rows, row_cap=row_cap, chunk_rows=chunk_rows, keep_all_rows=keep
            )
        return _read_csv(
            storage,
            key,
            max_rows=max_rows,
            row_cap=row_cap,
            chunk_rows=chunk_rows,
            keep_all_rows=keep,
            keep_leading_zeros=keep_leading_zeros,
            text_columns=tuple(text_columns),
        )

    held = _read_key(
        storage, key, resolved, max_rows, row_cap, chunk_rows, keep, keep_leading_zeros, text_columns
    )
    return _own(_READS.get_or_compute(held, read))


_READS: Final[ContentCache[ReadResult]] = ContentCache(
    6, budget=640 * 2**20, cost=lambda read: _read_bytes(read)
)
"""The files read lately, by the stored file and how it was read: Data Quality Manager reads the same upload again at every
step of a visit (the rows to look at, the whole file to count, to prepare and to check), 1.6 s each on half a million
rows. A read is handed out as a copy, so a caller may change what it gets."""


def _read_key(
    storage: Storage,
    key: str,
    file_format: str,
    max_rows: int | None,
    row_cap: int,
    chunk_rows: int,
    keep_all_rows: bool,
    keep_leading_zeros: bool,
    text_columns: Sequence[str],
) -> str | None:
    """What names this read: the file (where it is, how big, when it was written, which file it is) and every
    setting of the read. None for a store that has no file to look at."""
    try:
        path = storage.local_path(key)
        info = path.stat()
    except (AttributeError, NotImplementedError, OSError):
        return None
    return (
        f"{path}|{info.st_size}|{info.st_mtime_ns}|{info.st_ino}|{file_format}|{max_rows}|{row_cap}|{chunk_rows}"
        f"|{keep_all_rows}|{keep_leading_zeros}|{sorted(text_columns)}"
    )


def _read_bytes(read: ReadResult) -> int:
    """About what a read weighs: a cell's slot and a share of its text (each distinct text is held once)."""
    cells = read.frame.shape[0] * read.frame.shape[1]
    return cells * 16 * (1 if read.all_rows is None or read.all_rows is read.frame else 2)


def _own(read: ReadResult) -> ReadResult:
    """`read` with frames of its own (a copy of pointers to the same cells: 0.1 s on half a million rows)."""
    frame = read.frame.copy()
    every = None if read.all_rows is None else frame if read.all_rows is read.frame else read.all_rows.copy()
    return replace(read, frame=frame, all_rows=every)


def _read_csv(
    storage: Storage,
    key: str,
    *,
    max_rows: int | None,
    row_cap: int,
    chunk_rows: int,
    keep_all_rows: bool,
    keep_leading_zeros: bool = False,
    text_columns: tuple[str, ...] = (),
    sampler: _Sampler | None = None,
) -> ReadResult:
    size = storage.size_bytes(key)
    with storage.open_read(key) as handle:
        head = handle.read(SNIFF_BYTES)
    for encoding in detect_encoding(head):
        decoded = _decode_head(head, encoding)
        if decoded is None:
            continue
        head_text = _complete_lines(decoded)
        delimiter = sniff_delimiter(head_text)
        _check_header(_header_fields(head_text, delimiter))
        text_dtypes = _text_dtypes(
            head_text, delimiter, keep_leading_zeros=keep_leading_zeros, text_columns=text_columns
        )
        if sampler is not None:
            sampler.reset()
        try:
            return _read_csv_once(
                storage,
                key,
                encoding=encoding,
                delimiter=delimiter,
                head_text=head_text,
                size=size,
                max_rows=max_rows,
                row_cap=row_cap,
                chunk_rows=chunk_rows,
                keep_all_rows=keep_all_rows,
                text_dtypes=text_dtypes,
                sampler=sampler,
            )
        except UnicodeDecodeError:
            _LOG.info("ingest.encoding_retry encoding=%s", encoding)
            continue
    raise IngestError(
        "UPLOAD_ENCODING_UNSUPPORTED",
        "The file is not text the engine can read. Save it as UTF-8 CSV and upload it again.",
    )


def _read_csv_once(
    storage: Storage,
    key: str,
    *,
    encoding: str,
    delimiter: str,
    head_text: str,
    size: int,
    max_rows: int | None,
    row_cap: int,
    chunk_rows: int,
    keep_all_rows: bool,
    text_dtypes: dict[str, type[str]] | None = None,
    sampler: _Sampler | None = None,
) -> ReadResult:
    """One decoded pass. Raises `UnicodeDecodeError` so the caller can try the next codec."""
    import pandas as pd

    bounded = max_rows is not None
    cap = max_rows if max_rows is not None else row_cap
    kept: list[pd.DataFrame] = []
    every: list[pd.DataFrame] = []
    empty: pd.DataFrame | None = None
    rows_kept = 0
    row_count = 0
    digest = _ContentDigest()

    with storage.open_read(key) as raw:
        text = io.TextIOWrapper(raw, encoding=encoding, newline="")
        try:
            reader = pd.read_csv(
                text,
                sep=delimiter,
                chunksize=max(1, min(chunk_rows, cap) if bounded else chunk_rows),
                header=0,
                quotechar='"',
                doublequote=True,
                escapechar=None,
                skipinitialspace=True,
                skip_blank_lines=True,
                keep_default_na=True,
                na_values=[""],
                dtype=text_dtypes or None,
                engine="c",
                on_bad_lines="warn",
                encoding=None,
            )
            for chunk in reader:
                if empty is None:
                    empty = chunk.iloc[0:0]
                row_count += len(chunk)
                if not bounded:
                    digest.update(chunk)
                if keep_all_rows:
                    every.append(chunk)
                if sampler is not None:
                    sampler.update(chunk)
                elif rows_kept < cap:
                    take = chunk if rows_kept + len(chunk) <= cap else chunk.iloc[: cap - rows_kept]
                    kept.append(take)
                    rows_kept += len(take)
                elif bounded:
                    break
        except pd.errors.EmptyDataError as exc:
            raise IngestError(
                "UPLOAD_NO_COLUMNS", "The first row of the file does not contain column names."
            ) from exc
        except pd.errors.ParserError as exc:
            raise IngestError("UPLOAD_UNREADABLE", _UNREADABLE_MESSAGE.format(format="CSV")) from exc

    if empty is None:
        raise IngestError("UPLOAD_NO_ROWS", "The file has a header row but no data rows.")
    frame = kept[0] if len(kept) == 1 else pd.concat(kept, ignore_index=True) if kept else empty
    frame = frame.reset_index(drop=True)
    if sampler is not None:
        frame = sampler.frame(empty)
        rows_kept = len(frame)
    if bounded:
        row_count = max(_estimate_rows(head_text, delimiter, size=size, encoding=encoding), rows_kept)
    if row_count == 0:
        raise IngestError("UPLOAD_NO_ROWS", "The file has a header row but no data rows.")
    return ReadResult(
        frame=frame,
        file_format="csv",
        delimiter=delimiter,
        encoding=encoding,
        row_count=row_count,
        row_count_estimated=bounded,
        truncated=row_count > len(frame),
        fingerprint=None if bounded else digest.finish(frame, n_rows=row_count),
        text_columns=tuple(text_dtypes or ()),
        all_rows=_all_rows(frame, every) if keep_all_rows else None,
    )


def _all_rows(frame: pd.DataFrame, every: list[pd.DataFrame]) -> pd.DataFrame:
    """Every chunk of the file as one frame; the capped frame itself when the cap took them all.

    Reusing `frame` when nothing was cut is not only cheaper, it is the guarantee that a file under
    the cap reads back as the very frame an uncapped read would build - same chunks, same `concat`.
    """
    import pandas as pd

    if sum(len(chunk) for chunk in every) == len(frame):
        return frame
    return pd.concat(every, ignore_index=True)


def _read_parquet(
    storage: Storage,
    key: str,
    *,
    max_rows: int | None,
    row_cap: int,
    chunk_rows: int,
    keep_all_rows: bool,
) -> ReadResult:
    import pyarrow as pa

    cap = row_cap if max_rows is None else min(max_rows, row_cap)
    try:
        parquet_file = _open_parquet(storage, key)
        row_count = int(parquet_file.metadata.num_rows)
        names = tuple(str(name) for name in parquet_file.schema_arrow.names)
        _check_header(names)
        if row_count == 0:
            raise IngestError("UPLOAD_NO_ROWS", "The file has a header row but no data rows.")
        frame, digest, every = _parquet_frame(
            parquet_file, cap=cap, chunk_rows=chunk_rows, bounded=max_rows, keep_all_rows=keep_all_rows
        )
    except pa.ArrowInvalid as exc:
        raise IngestError("UPLOAD_UNREADABLE", _UNREADABLE_MESSAGE.format(format="Parquet")) from exc
    return ReadResult(
        frame=frame,
        file_format="parquet",
        delimiter=None,
        encoding="binary",
        row_count=row_count,
        row_count_estimated=False,
        truncated=row_count > len(frame),
        fingerprint=None if max_rows is not None else digest.finish(frame, n_rows=row_count),
        all_rows=_all_rows(frame, every) if keep_all_rows else None,
    )


def _parquet_frame(
    parquet_file: _ParquetReader,
    *,
    cap: int,
    chunk_rows: int,
    bounded: int | None,
    keep_all_rows: bool = False,
) -> tuple[pd.DataFrame, _ContentDigest, list[pd.DataFrame]]:
    """Row groups up to `cap`, folding every row of the file into the digest on the unbounded path.

    The third element is every batch read, when `keep_all_rows` asks for them, else empty.
    """
    import pandas as pd

    digest = _ContentDigest()
    kept: list[pd.DataFrame] = []
    every: list[pd.DataFrame] = []
    empty: pd.DataFrame | None = None
    rows_kept = 0
    for batch in parquet_file.iter_batches(batch_size=max(1, min(chunk_rows, cap) if cap else 1)):
        chunk = batch.to_pandas()
        if empty is None:
            empty = chunk.iloc[0:0]
        if bounded is None:
            digest.update(chunk)
        if keep_all_rows:
            every.append(chunk)
        if rows_kept < cap:
            take = chunk if rows_kept + len(chunk) <= cap else chunk.iloc[: cap - rows_kept]
            kept.append(take)
            rows_kept += len(take)
        elif bounded is not None:
            break
    if empty is None:
        empty = parquet_file.schema_arrow.empty_table().to_pandas()
    frame = kept[0] if len(kept) == 1 else pd.concat(kept, ignore_index=True) if kept else empty
    return frame.reset_index(drop=True), digest, every


def read_table(storage: Storage, key: str, *, max_rows: int | None = None) -> pd.DataFrame:
    """Read a CSV (sniffed delimiter, BOM tolerated) or Parquet upload into a data frame."""
    return read_upload(storage, key, max_rows=max_rows).frame


# ---------------------------------------------------------------------------
# A random sample of the whole file (Data Quality Manager's checks)
# ---------------------------------------------------------------------------
_PRIORITY: Final[str] = "__sample_priority__"
_POSITION: Final[str] = "__sample_position__"


class _Sampler:
    """A uniform random sample of `rows` rows from chunks, in file order, and exact facts for chosen columns.

    Each row draws a random number once; the rows with the smallest numbers are kept, so every row of the file had
    the same chance and the same file and seed always give the same rows. A file sorted by date or by outcome is
    not read as only its first rows."""

    def __init__(self, rows: int, seed: int, exact_columns: Sequence[str]) -> None:
        self.rows = max(1, rows)
        self._seed = seed
        self._names = tuple(dict.fromkeys(exact_columns))
        self.reset()

    def reset(self) -> None:
        """Forget every row seen: a pass that failed part way (the next encoding is tried) starts again."""
        import numpy as np

        self._rng = np.random.default_rng(self._seed)
        self._seen = 0
        self._kept: pd.DataFrame | None = None
        self.stats = {name: _StatsAccumulator(name) for name in self._names}

    def update(self, chunk: pd.DataFrame) -> None:
        import numpy as np
        import pandas as pd

        for name, accumulator in self.stats.items():
            if name in chunk.columns:
                accumulator.update(chunk[name])
        block = chunk.copy()
        block[_PRIORITY] = self._rng.random(len(chunk))
        block[_POSITION] = np.arange(self._seen, self._seen + len(chunk))
        self._seen += len(chunk)
        merged = block if self._kept is None else pd.concat([self._kept, block], ignore_index=True)
        self._kept = merged.nsmallest(self.rows, _PRIORITY) if len(merged) > self.rows else merged

    def frame(self, empty: pd.DataFrame | None) -> pd.DataFrame:
        if self._kept is None:
            assert empty is not None
            return empty
        ordered = self._kept.sort_values(_POSITION)
        return ordered.drop(columns=[_PRIORITY, _POSITION]).reset_index(drop=True)


@dataclass(frozen=True)
class SampleResult:
    """A random sample of the whole file, its exact row count, and exact facts for the columns asked for."""

    frame: pd.DataFrame
    row_count: int
    sampled: bool
    """True when the file has more rows than the sample."""
    exact: dict[str, ColumnStats]
    """Row, blank and distinct counts and the whole value list (while short) of each column asked for."""
    text_columns: tuple[str, ...] = ()


def read_sample(
    storage: Storage,
    key: str,
    *,
    rows: int,
    seed: int,
    file_format: Literal["csv", "parquet"] | None = None,
    exact_columns: Sequence[str] = (),
) -> SampleResult:
    """A uniform random sample of `rows` rows of the whole file, in file order, in one pass.

    IDs are read as text (`keep_leading_zeros`), so `0000123` stays `0000123`. `exact_columns` get exact counts and
    full value lists over every row of the file, not only the sampled ones (keys, consent, the outcome)."""
    resolved = file_format if file_format is not None else file_format_for(key)
    sampler = _Sampler(rows, seed, exact_columns)
    if resolved == "parquet":
        parquet_file = _open_parquet(storage, key)
        count = int(parquet_file.metadata.num_rows)
        if count == 0:
            raise IngestError("UPLOAD_NO_ROWS", "The file has a header row but no data rows.")
        empty: pd.DataFrame | None = None
        for batch in parquet_file.iter_batches(batch_size=CHUNK_ROWS):
            chunk = batch.to_pandas()
            empty = chunk.iloc[0:0] if empty is None else empty
            sampler.update(chunk)
        return SampleResult(
            frame=sampler.frame(empty),
            row_count=count,
            sampled=count > rows,
            exact={name: acc.finish() for name, acc in sampler.stats.items()},
        )
    read = _read_csv(
        storage,
        key,
        max_rows=None,
        row_cap=rows,
        chunk_rows=CHUNK_ROWS,
        keep_all_rows=False,
        keep_leading_zeros=True,
        sampler=sampler,
    )
    return SampleResult(
        frame=read.frame,
        row_count=read.row_count,
        sampled=read.row_count > len(read.frame),
        exact={name: acc.finish() for name, acc in sampler.stats.items()},
        text_columns=read.text_columns,
    )


# ---------------------------------------------------------------------------
# 1.12 Fingerprint
# ---------------------------------------------------------------------------
def fingerprint_columns(frame: pd.DataFrame) -> tuple[str, ...]:
    """Column names in FILE ORDER - the `columns` field, verbatim, never sorted."""
    return tuple(str(name) for name in frame.columns)


def schema_digest_line(frame: pd.DataFrame, types: Mapping[str, ColumnType]) -> str:
    """One tab-separated line per column, newline-joined. Includes the position, so it is order-aware."""
    lines = [
        f"{position}\t{name}\t{types[name].value}\t{frame[frame.columns[position]].dtype!s}"
        for position, name in enumerate(fingerprint_columns(frame))
    ]
    return "\n".join(lines)


def canonical_chunk_bytes(chunk: pd.DataFrame) -> bytes:
    """The one canonicaliser: stable across pandas dtypes, CSV/Parquet and chunk boundaries."""
    rendered = chunk.to_csv(
        index=False,
        header=False,
        lineterminator="\n",
        date_format=FINGERPRINT_DATE_FORMAT,
        float_format=FINGERPRINT_FLOAT_FORMAT,
        na_rep="",
    )
    return rendered.encode("utf-8")


# ---------------------------------------------------------------------------
# Rendering chunks in parallel (Plan A M37, DEC-097)
# ---------------------------------------------------------------------------
# `canonical_chunk_bytes` is the single most expensive thing a large build does: every cell of every
# source and of the dataset rendered as text, on one core. The digest itself is cheap and inherently
# sequential - one sha256 over the chunks in order - so the chunks are *rendered* in worker processes
# and *hashed* here, in the order they arrived. The bytes fed to sha256 are the same bytes in the same
# order as the in-process path, so every fingerprint is identical by construction, not by tolerance.
#
# Worker processes, not threads: pandas' CSV writer holds the GIL. Spawned, not forked: a build runs
# on the API's job thread, and forking a process that has other threads can deadlock on a lock one
# of them held. A digest only reaches for the pool at its second chunk, so a file under one chunk
# (every test fixture, most uploads) never starts it and behaves exactly as it always did.
_PARALLEL_FROM_CHUNK: Final[int] = 2
"""The chunk at which a digest starts rendering in the pool; the first is always rendered here."""

_MAX_RENDER_WORKERS: Final[int] = 8


def _render_workers() -> int:
    """Worker processes for rendering: every core but one, which keeps parsing and hashing."""
    return min(_MAX_RENDER_WORKERS, (os.cpu_count() or 1) - 1)


_pool: ProcessPoolExecutor | None = None
_pool_disabled = False
_pool_lock = threading.Lock()


def _render_pool() -> ProcessPoolExecutor | None:
    """The one process pool, started on first use; `None` where parallel rendering cannot help or run."""
    global _pool, _pool_disabled
    if _pool is not None or _pool_disabled:
        return _pool
    with _pool_lock:
        if _pool is None and not _pool_disabled:
            workers = _render_workers()
            if workers < 2:
                _pool_disabled = True
                return None
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor

            try:
                _pool = ProcessPoolExecutor(
                    max_workers=workers, mp_context=multiprocessing.get_context("spawn")
                )
            except (OSError, ValueError, NotImplementedError) as exc:
                _LOG.warning(
                    "fingerprint: parallel rendering unavailable (%s); rendering in-process",
                    type(exc).__name__,
                )
                _pool_disabled = True
                return None
            atexit.register(_shutdown_render_pool)
            _LOG.info("fingerprint: rendering chunks in %d worker processes", workers)
    return _pool


def _shutdown_render_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None


def _disable_render_pool() -> None:
    """Stop using a pool that has failed; every later chunk is rendered in-process."""
    global _pool_disabled
    _pool_disabled = True
    _shutdown_render_pool()


class _ContentDigest:
    """Streams `canonical_chunk_bytes` into one sha256 and seals it with the schema at the end.

    From its second chunk on, a chunk is rendered in the render pool and hashed here in arrival
    order, with at most two chunks per worker in flight so memory stays bounded. Each pending chunk
    is kept with its future: if a worker fails, that chunk is rendered in-process and the pool is
    retired, so a broken pool costs time and never changes a fingerprint.
    """

    def __init__(self) -> None:
        self._content = hashlib.sha256()
        self._rows = 0
        self._chunks = 0
        self._pending: deque[tuple[Future[bytes], pd.DataFrame]] = deque()

    def update(self, chunk: pd.DataFrame) -> None:
        self._rows += len(chunk)
        self._chunks += 1
        pool = _render_pool() if self._chunks >= _PARALLEL_FROM_CHUNK else None
        if pool is None:
            self._drain()
            self._content.update(canonical_chunk_bytes(chunk))
            return
        try:
            self._pending.append((pool.submit(canonical_chunk_bytes, chunk), chunk))
        except RuntimeError:  # the pool was shut down under us (interpreter exit, a failed worker)
            self._drain()
            self._content.update(canonical_chunk_bytes(chunk))
            return
        while len(self._pending) > 2 * _render_workers():
            self._hash_next()

    def _hash_next(self) -> None:
        future, chunk = self._pending.popleft()
        try:
            rendered = future.result()
        except Exception as exc:  # any worker failure falls back to the in-process render
            if not _pool_disabled:  # once: every chunk still in flight fails the same way
                _LOG.warning(
                    "fingerprint: a render worker failed (%s); rendering in-process", type(exc).__name__
                )
            _disable_render_pool()
            rendered = canonical_chunk_bytes(chunk)
        self._content.update(rendered)

    def _drain(self) -> None:
        while self._pending:
            self._hash_next()

    def finish(
        self,
        frame: pd.DataFrame,
        *,
        types: Mapping[str, ColumnType] | None = None,
        n_rows: int | None = None,
    ) -> DatasetFingerprint:
        self._drain()
        resolved = types if types is not None else _inferred_types(frame)
        outer = hashlib.sha256()
        outer.update(FINGERPRINT_HEADER)
        outer.update(schema_digest_line(frame, resolved).encode("utf-8"))
        outer.update(b"\n")
        outer.update(self._content.digest())
        return DatasetFingerprint(
            hash=FINGERPRINT_PREFIX + outer.hexdigest(),
            algorithm=FINGERPRINT_ALGORITHM,
            n_rows=self._rows if n_rows is None else n_rows,
            columns=fingerprint_columns(frame),
        )


def _inferred_types(frame: pd.DataFrame) -> dict[str, ColumnType]:
    return {str(name): infer_column_type(frame[name]) for name in frame.columns}


def dataset_fingerprint(
    frame: pd.DataFrame,
    types: Mapping[str, ColumnType] | None = None,
    *,
    chunk_rows: int = CHUNK_ROWS,
    n_rows: int | None = None,
) -> DatasetFingerprint:
    """Fingerprint a whole in-memory frame; equal to the streaming digest of the same rows.

    Deliberately sensitive to row order and to column order (§1.12): a seeded split sends different
    rows to train and test when the rows arrive in a different order, so row-permuted data is not
    the same input and must not claim the same identity.
    """
    whole = frame_digest(frame)
    key = (
        None
        if whole is None
        else f"{whole}|{chunk_rows}|{n_rows}|{sorted(types.items()) if types is not None else None}"
    )
    return _FINGERPRINTS.get_or_compute(key, lambda: _dataset_fingerprint(frame, types, chunk_rows, n_rows))


_FINGERPRINTS: Final[ContentCache[DatasetFingerprint]] = ContentCache(16)
"""Fingerprints by what the table holds: the same rows are not hashed twice."""


def _dataset_fingerprint(
    frame: pd.DataFrame, types: Mapping[str, ColumnType] | None, chunk_rows: int, n_rows: int | None
) -> DatasetFingerprint:
    digest = _ContentDigest()
    step = max(1, chunk_rows)
    for start in range(0, len(frame), step):
        digest.update(frame.iloc[start : start + step])
    return digest.finish(frame, types=types, n_rows=n_rows)


# ---------------------------------------------------------------------------
# 1.4 Type inference
# ---------------------------------------------------------------------------
def _numeric_parse_rate(values: pd.Series[Any]) -> tuple[float, pd.Series[Any]]:
    import pandas as pd

    parsed = pd.to_numeric(values, errors="coerce")
    return float(parsed.notna().mean()), parsed


def _datetime_parse_rate(values: pd.Series[Any]) -> tuple[float, pd.Series[Any]]:
    import pandas as pd

    text = values.astype(str)
    distinct = (
        text.drop_duplicates()
    )  # each spelling is read once, then spread (format="mixed" reads one at a time)
    try:
        read = pd.to_datetime(distinct, errors="coerce", format="mixed")
    except (ValueError, TypeError):
        return 0.0, pd.Series([], dtype="datetime64[ns]")
    parsed = pd.Series(text.map(pd.Series(read.array, index=pd.Index(distinct.array, dtype=object))))
    parsed = pd.Series(parsed.array, index=values.index)
    return float(parsed.notna().mean()), parsed


def _all_midnight(values: pd.Series[Any]) -> bool:
    observed = values.dropna()
    if len(observed) == 0:
        return True
    return bool((observed.dt.normalize() == observed).all())


_COLUMN_TYPES: Final[ContentCache[ColumnType]] = ContentCache(64)


def infer_column_type(series: pd.Series[Any]) -> ColumnType:
    """The engine-level type of `series`, by the ordered table of §1.4.

    The order *is* the mixed-column rule: a column is whatever the earliest branch it satisfies says
    it is. Branch 8 (numeric text) precedes branch 9 (datetime text), so a column of digit strings is
    an integer column and never a date. The answer is kept by what the column holds.
    """
    return _COLUMN_TYPES.get_or_compute(content_digest(series), lambda: _infer_column_type(series))


def _infer_column_type(series: pd.Series[Any]) -> ColumnType:
    import pandas as pd

    observed = series.dropna()
    if len(observed) == 0:
        return ColumnType.STRING
    distinct = int(observed.nunique(dropna=True))

    # 1 - a real boolean dtype
    if pd.api.types.is_bool_dtype(series):
        return ColumnType.BOOLEAN
    # 2 - a real datetime dtype
    if pd.api.types.is_datetime64_any_dtype(series):
        return ColumnType.DATE if _all_midnight(observed) else ColumnType.DATETIME
    if pd.api.types.is_integer_dtype(series):
        # 3 - a 0/1 integer column is a boolean in disguise
        if distinct == 2 and set(observed.unique()) <= {0, 1}:
            return ColumnType.BOOLEAN
        # 4
        return ColumnType.INTEGER
    if pd.api.types.is_float_dtype(series):
        # 5 - a 0.0/1.0 float column is a boolean in disguise
        if distinct == 2 and set(observed.unique()) <= {0.0, 1.0}:
            return ColumnType.BOOLEAN
        # 6 - whole floats are integers that pandas widened for a null
        whole = bool((observed % 1 == 0).all()) and float(observed.abs().max()) < 2**53
        return ColumnType.INTEGER if whole else ColumnType.FLOAT

    text = observed.astype(str)
    # 7 - two distinct boolean tokens
    if distinct == 2:
        tokens = {str(value).strip().lower() for value in observed.unique()}
        if tokens <= BOOL_TOKENS and tokens & BOOL_TRUE_TOKENS and tokens & BOOL_FALSE_TOKENS:
            return ColumnType.BOOLEAN
    # 8 - numeric text, BEFORE any date parsing
    if distinct > 2:
        rate, parsed = _numeric_parse_rate(observed)
        if rate >= NUMERIC_PARSE_RATE:
            values = parsed.dropna()
            integral = bool((values % 1 == 0).all()) and float(values.abs().max()) < 2**53
            return ColumnType.INTEGER if integral else ColumnType.FLOAT
    # 9 - datetime text
    rate, parsed = _datetime_parse_rate(observed)
    if rate >= DATETIME_PARSE_RATE:
        return ColumnType.DATE if _all_midnight(parsed) else ColumnType.DATETIME
    # 10 - long free text
    if float(text.str.len().mean()) > TEXT_MEAN_LENGTH:
        return ColumnType.TEXT
    # 11
    return ColumnType.STRING


# ---------------------------------------------------------------------------
# 1.5 PII detection
# ---------------------------------------------------------------------------
# The detector table lives in `engine.pii`, the one definition (DEC-092); these names are
# re-exported because validate, the generative redaction and the tests have always read them here.
NAME_MIN_DISTINCT_RATIO: Final[float] = pii.NAME_MIN_DISTINCT_RATIO

PII_DETECTORS: Final[tuple[PiiDetector, ...]] = pii.VALUE_DETECTORS
"""The value-shaped detectors, in the order `detect_pii` reports them.

The name-only detectors (address, SSN, passport) are `engine.pii.NAME_ONLY_DETECTORS`; `detect_pii`
runs both, and this tuple keeps its long-standing meaning - the detectors with a value pattern - for
the free-text redaction and the fixture tests that read their patterns.
"""


def detect_pii(series: pd.Series[Any], name: str, inferred: ColumnType) -> tuple[str, ...]:
    """Detector kinds that fired. Never returns, stores or logs a value.

    The one detector (`engine.pii.detect_pii`), under the name validate and every test have always
    called; `engine.stages.prepare` calls the same function, so the report and the redaction agree.
    """
    return pii.detect_pii(series, name, inferred)


# ---------------------------------------------------------------------------
# 1.6 Per-column profiling
# ---------------------------------------------------------------------------
def _cell_str(value: object, *, mask_free_text: bool = False) -> str:
    """One cell as the UI shows it: empty for a null, ISO for a date, no `repr` artefacts.

    `mask_free_text` replaces every contact inside the text with its marker *before* the cell is cut
    to `MAX_CELL_CHARS`: cutting first could leave half a phone number - too short for the pattern
    to recognise, long enough for a person to (DEC-095).
    """
    import pandas as pd

    if value is None or value is pd.NaT or value is pd.NA:
        return ""
    if pd.api.types.is_bool(value):
        return "true" if value else "false"
    if isinstance(value, pd.Timestamp):
        rendered = value.date().isoformat() if value == value.normalize() else value.isoformat()
    elif isinstance(value, float):
        if math.isnan(value):
            return ""
        rendered = str(int(value)) if value.is_integer() else str(value)
    elif isinstance(value, (datetime, date)):
        rendered = value.isoformat()
    else:
        rendered = str(value)
    if mask_free_text:
        rendered = pii.redact_text(rendered)[0]
    if len(rendered) > MAX_CELL_CHARS:
        return rendered[: MAX_CELL_CHARS - 1] + "…"
    return rendered


def _numeric_summary(series: pd.Series[Any]) -> tuple[float | None, float | None, float | None]:
    import pandas as pd

    try:
        numeric = pd.to_numeric(series, errors="coerce")
    except (TypeError, ValueError):
        return None, None, None
    observed = numeric.dropna()
    if len(observed) == 0:
        return None, None, None
    return (
        round(float(observed.min()), 4),
        round(float(observed.max()), 4),
        round(float(observed.mean()), 4),
    )


def _top_categories(
    series: pd.Series[Any], *, non_null: int, mask_free_text: bool = False
) -> tuple[CategoryCount, ...]:
    counts = series.value_counts(dropna=True)
    ordered = sorted(
        ((_cell_str(value, mask_free_text=mask_free_text), int(count)) for value, count in counts.items()),
        key=lambda item: (-item[1], item[0]),
    )
    return tuple(
        CategoryCount(value=value, count=count, share=round(count / non_null, 4))
        for value, count in ordered[:TOP_CATEGORIES]
    )


_COLUMN_PROFILES: Final[ContentCache[ColumnProfile]] = ContentCache(64)
"""Column profiles by what the column holds: a Data Quality Manager visit profiles the same big table at every step, and a
step that changed one column should read only that column again."""


def profile_column(
    series: pd.Series[Any], *, position: int, profiled_rows: int, time_like: re.Pattern[str]
) -> ColumnProfile:
    """Everything the profile records about one column; PII content never reaches a field."""
    digest = content_digest(series)
    key = (
        None
        if digest is None
        else f"{digest}|{position}|{profiled_rows}|{time_like.pattern}|{time_like.flags}"
    )
    return _COLUMN_PROFILES.get_or_compute(
        key,
        lambda: _profile_column(series, position=position, profiled_rows=profiled_rows, time_like=time_like),
    )


def _profile_column(
    series: pd.Series[Any], *, position: int, profiled_rows: int, time_like: re.Pattern[str]
) -> ColumnProfile:
    name = str(series.name)
    inferred = infer_column_type(series)
    null_count = int(series.isna().sum())
    non_null = profiled_rows - null_count
    distinct_count = int(series.nunique(dropna=True))
    is_unique = distinct_count == non_null and null_count < profiled_rows
    pii_kinds = detect_pii(series, name, inferred)
    # A column that IS personal data is hidden whole; a free-text column that only MENTIONS some is
    # shown with each mention replaced by a marker, and is otherwise untouched (DEC-095).
    free_text = not pii_kinds and pii.is_free_text(series, inferred)
    free_text_kinds = pii.free_text_pii(series, inferred) if free_text else ()

    if pii_kinds:
        sample_values: tuple[str, ...] = (REDACTED,) * min(SAMPLE_VALUES, max(non_null, 0))
        top_categories: tuple[CategoryCount, ...] = ()
    else:
        sample_values = tuple(
            _cell_str(value, mask_free_text=free_text) for value in series.dropna().head(SAMPLE_VALUES)
        )
        wanted = inferred in _CATEGORICAL_TYPES or distinct_count <= TOP_CATEGORIES_MAX_DISTINCT
        top_categories = (
            _top_categories(series, non_null=non_null, mask_free_text=free_text)
            if wanted and non_null
            else ()
        )

    minimum, maximum, mean = _numeric_summary(series) if inferred in _NUMERIC_TYPES else (None, None, None)
    looks_like_id = (
        is_unique
        and null_count == 0
        and profiled_rows >= ID_MIN_ROWS
        and distinct_count >= ID_DISTINCT_RATIO * profiled_rows
        and inferred in _ID_LIKE_TYPES
    )
    return ColumnProfile(
        name=name,
        position=position,
        dtype=str(series.dtype),
        inferred_type=inferred,
        null_count=null_count,
        null_rate=round(null_count / profiled_rows, 4) if profiled_rows else 0.0,
        distinct_count=distinct_count,
        is_unique=is_unique,
        is_constant=distinct_count == 1,
        sample_values=sample_values,
        minimum=minimum,
        maximum=maximum,
        mean=mean,
        top_categories=top_categories,
        looks_like_id=looks_like_id,
        looks_like_time=bool(time_like.search(name)) or inferred in _TEMPORAL_TYPES,
        pii_kinds=pii_kinds,
        free_text_pii_kinds=free_text_kinds,
    )


# ---------------------------------------------------------------------------
# 1.7 Whole-table profiling
# ---------------------------------------------------------------------------
def _preview_rows(df: pd.DataFrame, columns: Sequence[ColumnProfile]) -> tuple[tuple[str, ...], ...]:
    """The first rows as the Setup preview shows them: PII columns hidden, free-text PII masked."""
    redact = tuple(bool(column.pii_kinds) for column in columns)
    free_text = tuple(
        not column.pii_kinds and pii.is_free_text(df.iloc[:, position], column.inferred_type)
        for position, column in enumerate(columns)
    )
    head = df.head(PREVIEW_ROWS)

    def shown(row: int, position: int) -> str:
        if redact[position]:
            return REDACTED
        return _cell_str(head.iat[row, position], mask_free_text=free_text[position])

    return tuple(
        tuple(shown(row, position) for position in range(len(head.columns))) for row in range(len(head))
    )


def profile_dataset(
    df: pd.DataFrame,
    config: UseCaseConfig,
    *,
    upload_id: str,
    file_name: str,
    file_format: Literal["csv", "parquet"],
    file_size_bytes: int,
    delimiter: str | None,
    encoding: str,
    row_count: int | None = None,
    fingerprint: DatasetFingerprint | None = None,
) -> DatasetProfile:
    """Describe the uploaded table: per-column types, nulls, distincts and the preview rows.

    `row_count` is the file's row count when `df` holds only the capped prefix (DEC-046);
    `fingerprint` is the one `read_upload` computed over *every* row, and is recomputed from `df`
    only when the caller has none - the single-pass caller always passes it.
    """
    started = perf_counter()
    profiled_rows = len(df)
    total_rows = profiled_rows if row_count is None else row_count
    time_like = re.compile(config.catalog.column_name_patterns.time_like, re.IGNORECASE)
    columns = tuple(
        profile_column(df[name], position=position, profiled_rows=profiled_rows, time_like=time_like)
        for position, name in enumerate(df.columns)
    )
    column_count = len(columns)
    cells = profiled_rows * column_count
    nulls = sum(column.null_count for column in columns)
    profile = DatasetProfile(
        upload_id=upload_id,
        file_name=file_name,
        file_size_bytes=file_size_bytes,
        file_format=file_format,
        delimiter=delimiter,
        encoding=encoding,
        row_count=total_rows,
        column_count=column_count,
        columns=columns,
        primary_key_candidates=primary_key_candidates(columns, config),
        time_column_candidates=time_column_candidates(columns, config),
        target_candidate=target_candidate(columns, config),
        preview_rows=_preview_rows(df, columns),
        missing_value_rate_pct=round(100 * nulls / cells, 2) if cells else 0.0,
        fingerprint=(
            fingerprint
            if fingerprint is not None
            else dataset_fingerprint(df, _column_types(columns), n_rows=total_rows)
        ),
        profiled_at=utc_now(),
    )
    log_stage(_LOG, "ingest", rows=profiled_rows, seconds=perf_counter() - started)
    return profile


def _column_types(columns: Sequence[ColumnProfile]) -> dict[str, ColumnType]:
    return {column.name: column.inferred_type for column in columns}


# ---------------------------------------------------------------------------
# 1.8 Candidate detection
# ---------------------------------------------------------------------------
def _id_like_pattern(config: UseCaseConfig) -> re.Pattern[str]:
    configured: object = getattr(config.catalog.column_name_patterns, "id_like", None)
    pattern = configured if isinstance(configured, str) and configured else DEFAULT_ID_LIKE_PATTERN
    return re.compile(pattern, re.IGNORECASE)


def _identifier_of(name: str) -> str:
    """The name a configuration can use for a header: itself, or its safe internal form (DEC-093).

    A use case's template and hints are identifiers, so a config can only say
    `default_payment_next_month`; the published file says `default.payment.next.month`. Matching on
    the safe form lets the configured name find the client's header - and the header, not the
    configured name, is what is offered, so every later stage still sees the file's own columns.
    """
    from engine.column_names import is_safe_name, safe_base

    return name if is_safe_name(name) else safe_base(name)


def _hint_rank(name: str, hints: Sequence[str]) -> int | None:
    lowered = name.lower()
    identifier = _identifier_of(name).lower()
    for index, hint in enumerate(hints):
        if hint.lower() in {lowered, identifier}:
            return index
    return None


def primary_key_candidates(columns: Sequence[ColumnProfile], config: UseCaseConfig) -> tuple[str, ...]:
    """Unique, non-null columns: configured hints first, then id-like names, then file position."""
    id_like = _id_like_pattern(config)
    ranked: list[tuple[int, int, int, str]] = []
    for column in columns:
        if not (column.is_unique and column.null_count == 0):
            continue
        hint = _hint_rank(column.name, config.primary_key_hints)
        if hint is not None:
            ranked.append((0, hint, column.position, column.name))
        elif id_like.search(column.name):
            ranked.append((1, 0, column.position, column.name))
        else:
            ranked.append((2, 0, column.position, column.name))
    return tuple(name for _, _, _, name in sorted(ranked))


def time_column_candidates(columns: Sequence[ColumnProfile], config: UseCaseConfig) -> tuple[str, ...]:
    """Columns whose name looks time-like AND whose values parse as dates (plan §6.3)."""
    time_like = re.compile(config.catalog.column_name_patterns.time_like, re.IGNORECASE)
    ranked: list[tuple[int, int, int, str]] = []
    for column in columns:
        if not (time_like.search(column.name) and column.inferred_type in _TEMPORAL_TYPES):
            continue
        hint = _hint_rank(column.name, config.time_column_hints)
        if hint is not None:
            ranked.append((0, hint, column.position, column.name))
        else:
            ranked.append((1, 0, column.position, column.name))
    return tuple(name for _, _, _, name in sorted(ranked))


def target_candidate(columns: Sequence[ColumnProfile], config: UseCaseConfig) -> str | None:
    """The configured target column when the file carries it. Never guessed from the data."""
    configured = config.target.column
    if not configured:
        return None
    names = [column.name for column in columns]
    if configured in names:
        return configured
    matches = [name for name in names if name.lower() == configured.lower()]
    if not matches:
        matches = [name for name in names if _identifier_of(name).lower() == configured.lower()]
    return matches[0] if len(matches) == 1 else None


# ---------------------------------------------------------------------------
# 1.9 Problem-type detection
# ---------------------------------------------------------------------------
def detect_problem_type(profile: DatasetProfile, target: str) -> ProblemType:
    """The prototype's `detectType`, driven by the profile's measured numbers rather than five rows."""
    column = next((c for c in profile.columns if c.name == target), None)
    if column is None:
        return ProblemType.BINARY_CLASSIFICATION
    if column.distinct_count <= 2:
        return ProblemType.BINARY_CLASSIFICATION
    if column.inferred_type in {ColumnType.INTEGER, ColumnType.FLOAT}:
        return ProblemType.FORECASTING if profile.time_column_candidates else ProblemType.REGRESSION
    return ProblemType.BINARY_CLASSIFICATION


# ---------------------------------------------------------------------------
# 1.10 The exact second pass for above-cap files
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ColumnStats:
    """Exact per-column facts for a file larger than the profiling cap (DEC-054)."""

    name: str
    row_count: int
    null_count: int
    distinct_count: int
    is_unique: bool
    value_counts: dict[str, int]


class _StatsAccumulator:
    """Row count, null count and the distinct set of one column, accumulated chunk by chunk."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.rows = 0
        self.nulls = 0
        self.values: dict[str, int] = {}
        self.distinct = 0

    def update(self, series: pd.Series[Any]) -> None:
        self.rows += len(series)
        self.nulls += int(series.isna().sum())
        for value, count in series.value_counts(dropna=True).items():
            key = _cell_str(value)
            self.values[key] = self.values.get(key, 0) + int(count)
        self.distinct = len(self.values)

    def finish(self) -> ColumnStats:
        non_null = self.rows - self.nulls
        return ColumnStats(
            name=self.name,
            row_count=self.rows,
            null_count=self.nulls,
            distinct_count=self.distinct,
            is_unique=self.distinct == non_null and self.nulls < self.rows,
            value_counts=(
                dict(sorted(self.values.items())) if self.distinct <= TOP_CATEGORIES_MAX_DISTINCT else {}
            ),
        )


def exact_column_stats(
    storage: Storage,
    key: str,
    columns: Sequence[str],
    *,
    file_format: Literal["csv", "parquet"],
    delimiter: str | None,
    encoding: str,
    chunk_rows: int = CHUNK_ROWS,
) -> dict[str, ColumnStats]:
    """A streaming pass restricted to `columns`, so `PK_*`, `TARGET_*` and the time check are exact.

    Used only when the file is larger than the profiling cap, and only for the primary key, target,
    time and consent columns - at most four, so the memory is one distinct-value set per column.
    """
    import pandas as pd

    wanted = list(dict.fromkeys(columns))
    accumulators = {name: _StatsAccumulator(name) for name in wanted}
    if not wanted:
        return {}
    if file_format == "parquet":
        parquet_file = _open_parquet(storage, key)
        for batch in parquet_file.iter_batches(batch_size=max(1, chunk_rows), columns=wanted):
            chunk = batch.to_pandas()
            for name in wanted:
                accumulators[name].update(chunk[name])
    else:
        with storage.open_read(key) as raw:
            text = io.TextIOWrapper(raw, encoding=encoding, newline="")
            reader = pd.read_csv(
                text,
                sep="," if delimiter is None else delimiter,
                chunksize=max(1, chunk_rows),
                header=0,
                usecols=wanted,
                skipinitialspace=True,
                skip_blank_lines=True,
                na_values=[""],
                engine="c",
                on_bad_lines="warn",
                encoding=None,
            )
            for chunk in reader:
                for name in wanted:
                    accumulators[name].update(chunk[name])
    return {name: accumulators[name].finish() for name in wanted}


# ---------------------------------------------------------------------------
# 1.11 Stage detail line
# ---------------------------------------------------------------------------
def ingest_detail(profile: DatasetProfile) -> str:
    """The `StageStatus.detail` of `StageKey.INGEST`: `"12K rows · 10 columns · CSV"`."""
    return (
        f"{humanise_count(profile.row_count)} rows · {profile.column_count} columns"
        f" · {profile.file_format.upper()}"
    )
