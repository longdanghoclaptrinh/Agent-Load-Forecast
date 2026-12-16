"""Turn a user-supplied CSV / Excel file into a clean hourly series for forecasting.

Handles what real files tend to have: unknown column names, day-first or
month-first dates, 5/10/15/30-minute data, duplicated timestamps and short
gaps. Anything that would silently produce a wrong forecast raises
`TableError`; anything fixed or suspicious is reported in `warnings`.
"""

from __future__ import annotations

import io
import re
import unicodedata
import warnings as _warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

MAX_FILL_GAP_HOURS = 3  # interpolate gaps up to this many consecutive hours

_TIME_HINT = re.compile(r"\b(date|time|timestamp|datetime|thoi ?gian|ngay|gio|period)\b")
_LOAD_HINT = re.compile(r"\b(load|loads|demand|consumption|phu ?tai|tai|cong ?suat|power|mw|kw|kwh|mwh|energy|tieu ?thu)\b")


class TableError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class HourlyInput:
    series: pd.Series                      # continuous hourly values, oldest first
    time_col: str
    value_col: str
    warnings: list[dict] = field(default_factory=list)


def _plain(name: str) -> str:
    """Lower-case, strip Vietnamese accents and separators: 'Phụ_tải (MW)' -> 'phu tai mw'."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def read_table(content: bytes, filename: str, sheet: str | int | None = None) -> pd.DataFrame:
    name = filename.lower()
    try:
        if name.endswith(".csv") or name.endswith(".txt"):
            text = content.decode("utf-8-sig", errors="replace")
            return pd.read_csv(io.StringIO(text), sep=None, engine="python")
        if name.endswith(".xlsx") or name.endswith(".xlsm"):
            return pd.read_excel(io.BytesIO(content), sheet_name=sheet if sheet is not None else 0, engine="openpyxl")
    except TableError:
        raise
    except Exception as e:
        raise TableError("INVALID_FILE", f"could not read {filename!r}: {type(e).__name__}: {e}") from None
    if name.endswith(".xls"):
        raise TableError("UNSUPPORTED_FILE", "old .xls format is not supported; save the file as .xlsx or .csv")
    raise TableError("UNSUPPORTED_FILE", f"unsupported file type {filename!r}; use .csv or .xlsx")


def _parse_times(col: pd.Series) -> pd.DatetimeIndex | None:
    """Parse a column as timestamps, choosing day-first or month-first by which gives a regular grid."""
    if pd.api.types.is_datetime64_any_dtype(col):
        return pd.DatetimeIndex(col)
    if pd.api.types.is_numeric_dtype(col):
        return None
    best, best_score = None, -1.0
    for dayfirst in (False, True):
        try:
            with _warnings.catch_warnings():  # pandas warns about format inference; we test both orders anyway
                _warnings.simplefilter("ignore", UserWarning)
                t = pd.to_datetime(col.astype(str), dayfirst=dayfirst, errors="coerce")   # fast: one inferred format
                if t.isna().mean() > 0.05:
                    t = pd.to_datetime(col.astype(str), format="mixed", dayfirst=dayfirst, errors="coerce")
        except (ValueError, TypeError):
            continue
        if t.isna().mean() > 0.05:
            continue
        diffs = pd.Series(t.dropna().sort_values().unique()).diff().dropna()
        score = (diffs == diffs.mode().iloc[0]).mean() if len(diffs) else 0.0
        if score > best_score:
            best, best_score = pd.DatetimeIndex(t), score
    return best


def _pick_time_col(df: pd.DataFrame, time_col: str | None) -> tuple[str, pd.DatetimeIndex]:
    if time_col is not None:
        if time_col not in df.columns:
            raise TableError("COLUMN_NOT_FOUND", f"time column {time_col!r} not found; columns: {list(map(str, df.columns))}")
        t = _parse_times(df[time_col])
        if t is None:
            raise TableError("INVALID_VALUES", f"column {time_col!r} does not contain timestamps")
        return time_col, t
    candidates = sorted(df.columns, key=lambda c: not _TIME_HINT.search(_plain(c)))  # hinted names first
    for c in candidates:
        t = _parse_times(df[c])
        if t is not None:
            return str(c), t
    raise TableError("COLUMN_NOT_FOUND",
                     "no timestamp column found (one column must hold date + hour, e.g. 2021-07-29 23:00); "
                     f"columns: {list(map(str, df.columns))}")


def _pick_value_col(df: pd.DataFrame, value_col: str | None, time_col: str, warnings: list) -> str:
    if value_col is not None:
        if value_col not in df.columns:
            raise TableError("COLUMN_NOT_FOUND", f"load column {value_col!r} not found; columns: {list(map(str, df.columns))}")
        return value_col
    numeric = [c for c in df.columns if c != time_col
               and pd.to_numeric(df[c], errors="coerce").notna().mean() > 0.9]
    hinted = [c for c in numeric if _LOAD_HINT.search(_plain(c))]
    if len(hinted) >= 1:
        if len(hinted) > 1:
            warnings.append({"code": "MULTIPLE_LOAD_COLUMNS",
                             "message": f"several columns look like load {list(map(str, hinted))}; used {str(hinted[0])!r}. "
                                        "Set 'value_col' to choose another."})
        return str(hinted[0])
    if len(numeric) == 1:
        return str(numeric[0])
    if not numeric:
        raise TableError("COLUMN_NOT_FOUND", f"no numeric column found; columns: {list(map(str, df.columns))}")
    raise TableError("AMBIGUOUS_COLUMN",
                     f"cannot tell which column is the load among {list(map(str, numeric))}; set 'value_col'")


def to_hourly(df: pd.DataFrame, need_hours: int, time_col: str | None = None,
              value_col: str | None = None) -> HourlyInput:
    """Pick columns, regularise to hourly and return the last `need_hours` hours."""
    if df.empty:
        raise TableError("INVALID_FILE", "the file has no rows")
    warnings: list[dict] = []
    tcol, times = _pick_time_col(df, time_col)
    vcol = _pick_value_col(df, value_col, tcol, warnings)

    values = pd.to_numeric(df[vcol], errors="coerce")
    s = pd.Series(values.to_numpy(dtype=float), index=times).loc[lambda x: x.index.notna()].sort_index()
    if s.index.tz is not None:
        s.index = s.index.tz_localize(None)

    if s.index.has_duplicates:
        n = int(s.index.duplicated().sum())
        s = s.groupby(level=0).mean()
        warnings.append({"code": "DUPLICATE_TIMESTAMPS_AVERAGED", "message": f"{n} duplicated timestamps were averaged"})

    if len(s) < 2:
        raise TableError("INSUFFICIENT_HISTORY", f"need at least {need_hours} hourly values, got {len(s)}")
    step = pd.Series(s.index).diff().median()
    if pd.isna(step):
        raise TableError("INSUFFICIENT_HISTORY", f"need at least {need_hours} hourly values, got {len(s)}")
    hour = pd.Timedelta(hours=1)
    if step > hour:
        raise TableError("UNSUPPORTED_FREQUENCY", f"data step is {step}; hourly or finer data is required")
    if step < hour:
        if hour % step != pd.Timedelta(0):
            raise TableError("UNSUPPORTED_FREQUENCY", f"data step {step} does not divide one hour")
        s = s.resample("h").mean()
        warnings.append({"code": "RESAMPLED_TO_HOURLY", "message": f"{step} data was averaged to hourly values"})

    # Keep the last `need_hours` hours on a regular grid ending at the last timestamp.
    end = s.index.max()
    grid = pd.date_range(end=end, periods=need_hours, freq="h")
    window = s.reindex(grid)
    if s.index.min() > grid[0]:
        have = int(window.notna().sum())
        raise TableError("INSUFFICIENT_HISTORY",
                         f"need {need_hours} hours (30 days) of data ending {end}, the file covers only ~{have} hours")
    missing = window.isna()
    if missing.any():
        runs = missing.groupby((~missing).cumsum()).sum()
        if runs.max() > MAX_FILL_GAP_HOURS:
            raise TableError("INVALID_VALUES",
                             f"the last {need_hours} hours have a gap of {int(runs.max())} consecutive missing hours "
                             f"(max {MAX_FILL_GAP_HOURS} can be filled)")
        window = window.interpolate(limit_direction="both")
        warnings.append({"code": "FILLED_GAPS",
                         "message": f"{int(missing.sum())} missing or non-numeric hourly values were interpolated"})
    if not _LOAD_HINT.search(_plain(vcol)):
        warnings.append({"code": "COLUMN_NAME_NOT_LOAD",
                         "message": f"column {vcol!r} does not look like electric load; the forecast is only validated on load data"})
    return HourlyInput(series=window, time_col=tcol, value_col=vcol, warnings=warnings)


def data_warnings(values: np.ndarray, period: int = 24) -> list[dict]:
    """Heuristic checks that the series behaves like electric load."""
    out = []
    v = np.asarray(values, dtype=float)
    if (v < 0).any():
        out.append({"code": "NEGATIVE_VALUES",
                    "message": f"{int((v < 0).sum())} negative values; electric load is normally positive"})
    if np.std(v) == 0:
        out.append({"code": "CONSTANT_SERIES", "message": "all values are equal; the forecast will be flat"})
    elif len(v) > 2 * period:
        ac = pd.Series(v).autocorr(period)
        if not np.isfinite(ac) or ac < 0.3:
            out.append({"code": "WEAK_DAILY_PATTERN",
                        "message": f"weak daily cycle (24 h autocorrelation {ac:.2f}); TimeBase relies on a daily pattern, "
                                   "accuracy may be poor"})
    return out
