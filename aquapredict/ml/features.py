from datetime import date, timedelta
import math
from typing import Dict, Iterable, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

# Fixed standard public holidays (month, day) so holiday indicator is deterministic
STANDARD_HOLIDAYS: Set[Tuple[int, int]] = {
    (1, 1),   # New Year's Day
    (1, 26),  # Republic Day
    (5, 1),   # Labour Day
    (8, 15),  # Independence Day
    (10, 2),  # Gandhi Jayanti
    (12, 25), # Christmas Day
}

NUMERIC_FEATURES: List[str] = [
    "lag_1",
    "lag_7",
    "roll_mean_7",
    "roll_mean_28",
    "sin_doy",
    "cos_doy",
    "occupants",
    "bedrooms",
    "is_holiday",
]

CATEGORICAL_FEATURES: List[str] = ["day_of_week"]

ALL_FEATURE_COLUMNS: List[str] = NUMERIC_FEATURES + CATEGORICAL_FEATURES


def is_holiday_date(d: date, custom_holidays: Optional[Set[date]] = None) -> int:
    """Return 1 if date is a configured or standard holiday, else 0."""
    if custom_holidays and d in custom_holidays:
        return 1
    if (d.month, d.day) in STANDARD_HOLIDAYS:
        return 1
    return 0


def compute_seasonal_encoding(d: date) -> Tuple[float, float]:
    """Encode day of year cyclically as (sin, cos)."""
    doy = d.timetuple().tm_yday
    angle = 2.0 * math.pi * doy / 365.25
    return math.sin(angle), math.cos(angle)


def build_feature_row(
    target_date: date,
    history_by_date: Dict[date, float],
    occupants: int,
    bedrooms: int,
    custom_holidays: Optional[Set[date]] = None,
) -> Dict[str, float]:
    """
    Build a single feature dictionary for target_date using ONLY history strictly
    before target_date. Missing days remain NaN so they are never treated as zero.
    """
    d_lag_1 = target_date - timedelta(days=1)
    d_lag_7 = target_date - timedelta(days=7)

    lag_1 = history_by_date.get(d_lag_1, np.nan)
    lag_7 = history_by_date.get(d_lag_7, np.nan)

    prev_7_vals = [
        history_by_date[target_date - timedelta(days=offset)]
        for offset in range(1, 8)
        if (target_date - timedelta(days=offset)) in history_by_date
        and not pd.isna(history_by_date[target_date - timedelta(days=offset)])
    ]
    prev_28_vals = [
        history_by_date[target_date - timedelta(days=offset)]
        for offset in range(1, 29)
        if (target_date - timedelta(days=offset)) in history_by_date
        and not pd.isna(history_by_date[target_date - timedelta(days=offset)])
    ]

    roll_mean_7 = float(np.mean(prev_7_vals)) if prev_7_vals else np.nan
    roll_mean_28 = float(np.mean(prev_28_vals)) if prev_28_vals else np.nan

    sin_doy, cos_doy = compute_seasonal_encoding(target_date)

    return {
        "lag_1": float(lag_1) if not pd.isna(lag_1) else np.nan,
        "lag_7": float(lag_7) if not pd.isna(lag_7) else np.nan,
        "roll_mean_7": roll_mean_7,
        "roll_mean_28": roll_mean_28,
        "sin_doy": sin_doy,
        "cos_doy": cos_doy,
        "occupants": float(occupants),
        "bedrooms": float(bedrooms),
        "is_holiday": float(is_holiday_date(target_date, custom_holidays)),
        "day_of_week": int(target_date.weekday()),
    }


def build_supervised_dataframe(
    records: Iterable[dict],
    custom_holidays: Optional[Set[date]] = None,
) -> pd.DataFrame:
    """
    Build a supervised DataFrame from reading dicts:
      {flat_id, reading_date, consumption_litres, occupants, bedrooms, is_fault_excluded}

    - Missing days are left as NaN on the daily grid (never treated as zero).
    - Fault-excluded readings are excluded from both target rows and lag features.
    - Rolling averages strictly exclude the day being predicted (shift(1)).
    """
    rows = list(records)
    if not rows:
        return pd.DataFrame(columns=["flat_id", "reading_date", "target"] + ALL_FEATURE_COLUMNS)

    raw_df = pd.DataFrame(rows)
    raw_df["reading_date"] = pd.to_datetime(raw_df["reading_date"]).dt.date
    raw_df = raw_df.sort_values(["flat_id", "reading_date"])

    feature_frames: List[pd.DataFrame] = []

    for flat_id, group in raw_df.groupby("flat_id", sort=True):
        occupants = int(group["occupants"].iloc[0])
        bedrooms = int(group["bedrooms"].iloc[0])

        min_d = group["reading_date"].min()
        max_d = group["reading_date"].max()
        full_dates = pd.date_range(start=min_d, end=max_d, freq="D")

        series_df = pd.DataFrame({"reading_date": full_dates.date})
        merged = series_df.merge(
            group[["reading_date", "consumption_litres", "is_fault_excluded"]],
            on="reading_date",
            how="left",
        )

        # Clean series: fault-excluded or missing readings are NaN
        clean_val = merged["consumption_litres"].where(
            merged["is_fault_excluded"].fillna(False) == False, np.nan
        )

        merged["lag_1"] = clean_val.shift(1)
        merged["lag_7"] = clean_val.shift(7)
        merged["roll_mean_7"] = clean_val.shift(1).rolling(window=7, min_periods=1).mean()
        merged["roll_mean_28"] = clean_val.shift(1).rolling(window=28, min_periods=1).mean()

        sin_vals: List[float] = []
        cos_vals: List[float] = []
        dow_vals: List[int] = []
        hol_vals: List[float] = []

        for d in merged["reading_date"]:
            s_val, c_val = compute_seasonal_encoding(d)
            sin_vals.append(s_val)
            cos_vals.append(c_val)
            dow_vals.append(d.weekday())
            hol_vals.append(float(is_holiday_date(d, custom_holidays)))

        merged["sin_doy"] = sin_vals
        merged["cos_doy"] = cos_vals
        merged["occupants"] = float(occupants)
        merged["bedrooms"] = float(bedrooms)
        merged["is_holiday"] = hol_vals
        merged["day_of_week"] = dow_vals
        merged["flat_id"] = flat_id
        merged["target"] = clean_val

        # Only keep rows where we have a valid non-fault target and at least 1 prior lag/rolling signal
        valid = merged[merged["target"].notna() & merged["roll_mean_28"].notna()].copy()
        feature_frames.append(
            valid[["flat_id", "reading_date", "target"] + ALL_FEATURE_COLUMNS]
        )

    if not feature_frames:
        return pd.DataFrame(columns=["flat_id", "reading_date", "target"] + ALL_FEATURE_COLUMNS)

    result = pd.concat(feature_frames, ignore_index=True)
    result = result.sort_values(["reading_date", "flat_id"]).reset_index(drop=True)
    return result
