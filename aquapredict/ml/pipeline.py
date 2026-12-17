from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from aquapredict.ml.features import (
    ALL_FEATURE_COLUMNS,
    CATEGORICAL_FEATURES,
    NUMERIC_FEATURES,
    build_feature_row,
    build_supervised_dataframe,
)


@dataclass
class HorizonMetrics:
    mae: Optional[float]
    rmse: Optional[float]
    r2: Optional[float]
    baseline_mae: Optional[float]
    baseline_rmse: Optional[float]
    baseline_r2: Optional[float]


@dataclass
class TrainingResult:
    pipeline: Pipeline
    train_start_date: date
    train_end_date: date
    test_start_date: date
    test_end_date: date
    train_rows: int
    test_rows: int
    next_day: HorizonMetrics
    seven_day: HorizonMetrics
    thirty_day: HorizonMetrics
    beats_baseline: bool
    baseline_comparison_note: str
    r2_explanation: str


def build_sklearn_pipeline() -> Pipeline:
    """Create the Scikit-learn preprocessing + LinearRegression Pipeline."""
    numeric_transformer = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
        ]
    )
    categorical_transformer = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="most_frequent")),
            (
                "onehot",
                OneHotEncoder(
                    categories=[list(range(7))],
                    handle_unknown="ignore",
                    sparse_output=False,
                ),
            ),
        ]
    )
    preprocessor = ColumnTransformer(
        transformers=[
            ("num", numeric_transformer, NUMERIC_FEATURES),
            ("cat", categorical_transformer, CATEGORICAL_FEATURES),
        ]
    )
    return Pipeline(
        steps=[
            ("preprocessor", preprocessor),
            ("regressor", LinearRegression()),
        ]
    )


def _compute_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    if len(y_true) == 0:
        return None, None, None
    mae = float(mean_absolute_error(y_true, y_pred))
    rmse = float(np.sqrt(mean_squared_error(y_true, y_pred)))
    # Allow negative R^2; handle constant y_true safely
    if len(y_true) < 2 or np.allclose(y_true, y_true[0]):
        r2 = 0.0 if np.allclose(y_true, y_pred) else -1.0
    else:
        r2 = float(r2_score(y_true, y_pred))
    return mae, rmse, r2


def _evaluate_recursive_horizon(
    pipeline: Pipeline,
    records: List[dict],
    test_dates: List[date],
    horizon: int,
    custom_holidays: Optional[Set[date]] = None,
) -> HorizonMetrics:
    """
    Evaluate recursive H-day forecasting across origin dates in the test window.
    For each origin t0, forecast t0+1 .. t0+horizon using only information <= t0
    and recursive predictions for intermediate days.
    Baseline predicts each day using the same weekday from the last known week <= t0.
    """
    if len(test_dates) < horizon:
        return HorizonMetrics(None, None, None, None, None, None)

    # Group clean actual readings by flat
    flat_meta: Dict[int, Tuple[int, int]] = {}
    flat_history: Dict[int, Dict[date, float]] = {}

    for row in records:
        fid = int(row["flat_id"])
        flat_meta[fid] = (int(row["occupants"]), int(row["bedrooms"]))
        if not row.get("is_fault_excluded", False) and row.get("consumption_litres") is not None:
            d = row["reading_date"]
            if isinstance(d, pd.Timestamp):
                d = d.date()
            flat_history.setdefault(fid, {})[d] = float(row["consumption_litres"])

    # Choose origin dates in test window spaced by max(1, horizon // 3) so evaluation is fast & thorough
    max_origin_idx = len(test_dates) - horizon
    step = 7 if horizon >= 7 else 1
    origin_indices = list(range(0, max_origin_idx + 1, step))
    if not origin_indices:
        origin_indices = [0]

    # Prepare simulation states across all (origin, flat) pairs so each horizon step
    # runs a single batched pipeline.predict() call instead of thousands of 1-row calls.
    states = []
    for idx in origin_indices:
        origin_date = test_dates[idx] - timedelta(days=1)
        for fid, full_hist in flat_history.items():
            known_hist = {d: v for d, v in full_hist.items() if d <= origin_date}
            if len(known_hist) < 7:
                continue
            occupants, bedrooms = flat_meta[fid]
            states.append(
                {
                    "fid": fid,
                    "origin_date": origin_date,
                    "occupants": occupants,
                    "bedrooms": bedrooms,
                    "known_hist": known_hist,
                    "sim_hist": dict(known_hist),
                    "full_hist": full_hist,
                }
            )

    if not states:
        return HorizonMetrics(None, None, None, None, None, None)

    y_true_all: List[float] = []
    y_pred_all: List[float] = []
    y_base_all: List[float] = []

    for h in range(1, horizon + 1):
        batch_feats = []
        batch_targets = []
        for st in states:
            target_d = st["origin_date"] + timedelta(days=h)
            feat = build_feature_row(
                target_date=target_d,
                history_by_date=st["sim_hist"],
                occupants=st["occupants"],
                bedrooms=st["bedrooms"],
                custom_holidays=custom_holidays,
            )
            batch_feats.append(feat)
            batch_targets.append((st, target_d))

        X_batch = pd.DataFrame(batch_feats, columns=ALL_FEATURE_COLUMNS)
        preds = np.maximum(0.0, pipeline.predict(X_batch))

        for (st, target_d), pred in zip(batch_targets, preds):
            pred_val = float(pred)
            st["sim_hist"][target_d] = pred_val
            full_hist = st["full_hist"]
            if target_d in full_hist:
                known_hist = st["known_hist"]
                base_d = target_d - timedelta(days=7 * ((h - 1) // 7 + 1))
                base_val = known_hist.get(base_d)
                if base_val is None:
                    for w in range(2, 5):
                        cand = target_d - timedelta(days=7 * w)
                        if cand in known_hist:
                            base_val = known_hist[cand]
                            break
                if base_val is not None:
                    y_true_all.append(full_hist[target_d])
                    y_pred_all.append(pred_val)
                    y_base_all.append(float(base_val))

    if not y_true_all:
        return HorizonMetrics(None, None, None, None, None, None)

    y_t = np.array(y_true_all, dtype=float)
    y_p = np.array(y_pred_all, dtype=float)
    y_b = np.array(y_base_all, dtype=float)

    mae, rmse, r2 = _compute_metrics(y_t, y_p)
    b_mae, b_rmse, b_r2 = _compute_metrics(y_t, y_b)

    return HorizonMetrics(
        mae=mae,
        rmse=rmse,
        r2=r2,
        baseline_mae=b_mae,
        baseline_rmse=b_rmse,
        baseline_r2=b_r2,
    )


def explain_r2(r2_val: Optional[float]) -> str:
    """Return a plain-language explanation of the R² value, especially if negative."""
    if r2_val is None:
        return "R² could not be calculated because there were insufficient test observations."
    if r2_val < 0:
        return (
            f"R² is negative ({r2_val:.3f}). A negative R² means the Linear Regression model's "
            "predictions had higher squared error than simply predicting the constant mean "
            "consumption of the test period (for example due to limited history, high household "
            "variability, or shifts between training and test periods)."
        )
    if r2_val < 0.3:
        return (
            f"R² is {r2_val:.3f}, indicating modest explanatory power over daily household variation."
        )
    return f"R² is {r2_val:.3f}, indicating the model explains {r2_val * 100:.1f}% of variance in the test set."


def train_and_evaluate(
    records: Iterable[dict],
    custom_holidays: Optional[Set[date]] = None,
    artifact_path: Optional[Path] = None,
) -> TrainingResult:
    """
    Train a single Scikit-learn Linear Regression Pipeline across all flats.
    - Splits chronologically by date: earliest 80% train, latest 20% test. Never shuffles.
    - Fits all preprocessing strictly on training data.
    - Evaluates next-day, 7-day, and 30-day metrics vs same-day-last-week baseline.
    """
    raw_records = list(records)
    df = build_supervised_dataframe(raw_records, custom_holidays=custom_holidays)
    if df.empty or df["reading_date"].nunique() < 10:
        raise ValueError(
            "At least 10 distinct days of non-fault readings with prior history are required to train and evaluate the model."
        )

    distinct_dates = sorted(df["reading_date"].unique())
    split_idx = max(1, int(len(distinct_dates) * 0.8))
    if split_idx >= len(distinct_dates):
        split_idx = len(distinct_dates) - 1

    train_dates = set(distinct_dates[:split_idx])
    test_dates = distinct_dates[split_idx:]

    train_df = df[df["reading_date"].isin(train_dates)].copy()
    test_df = df[df["reading_date"].isin(test_dates)].copy()

    if train_df.empty or test_df.empty:
        raise ValueError("Chronological 80/20 split resulted in an empty training or testing set.")

    X_train = train_df[ALL_FEATURE_COLUMNS]
    y_train = train_df["target"].to_numpy(dtype=float)

    X_test = test_df[ALL_FEATURE_COLUMNS]
    y_test = test_df["target"].to_numpy(dtype=float)

    pipeline = build_sklearn_pipeline()
    pipeline.fit(X_train, y_train)

    # Next-day predictions (clamped at 0 for non-negative consumption)
    raw_preds = pipeline.predict(X_test)
    next_day_preds = np.maximum(0.0, raw_preds)

    nd_mae, nd_rmse, nd_r2 = _compute_metrics(y_test, next_day_preds)

    # Baseline comparison on test rows with valid lag_7 (same day last week)
    valid_base_mask = test_df["lag_7"].notna().to_numpy()
    if valid_base_mask.any():
        base_true = y_test[valid_base_mask]
        base_pred = test_df.loc[valid_base_mask, "lag_7"].to_numpy(dtype=float)
        b_nd_mae, b_nd_rmse, b_nd_r2 = _compute_metrics(base_true, base_pred)
        # Also compare model on the exact same mask for fair beats_baseline decision
        m_masked_rmse = float(np.sqrt(mean_squared_error(base_true, next_day_preds[valid_base_mask])))
        m_masked_mae = float(mean_absolute_error(base_true, next_day_preds[valid_base_mask]))
    else:
        b_nd_mae, b_nd_rmse, b_nd_r2 = None, None, None
        m_masked_rmse, m_masked_mae = nd_rmse, nd_mae

    next_day_metrics = HorizonMetrics(
        mae=nd_mae,
        rmse=nd_rmse,
        r2=nd_r2,
        baseline_mae=b_nd_mae,
        baseline_rmse=b_nd_rmse,
        baseline_r2=b_nd_r2,
    )

    seven_day_metrics = _evaluate_recursive_horizon(
        pipeline, raw_records, test_dates, horizon=7, custom_holidays=custom_holidays
    )
    thirty_day_metrics = _evaluate_recursive_horizon(
        pipeline, raw_records, test_dates, horizon=30, custom_holidays=custom_holidays
    )

    beats_baseline = False
    if b_nd_rmse is not None and b_nd_mae is not None and m_masked_rmse is not None and m_masked_mae is not None:
        beats_baseline = (m_masked_rmse < b_nd_rmse) and (m_masked_mae <= b_nd_mae)
        if beats_baseline:
            comparison_note = (
                f"Model BEATS the same-day-last-week baseline on next-day testing "
                f"(Model RMSE {nd_rmse:.2f} L vs Baseline RMSE {b_nd_rmse:.2f} L; "
                f"Model MAE {nd_mae:.2f} L vs Baseline MAE {b_nd_mae:.2f} L)."
            )
        else:
            comparison_note = (
                f"Model DOES NOT BEAT the same-day-last-week baseline on next-day testing "
                f"(Model RMSE {nd_rmse:.2f} L vs Baseline RMSE {b_nd_rmse:.2f} L; "
                f"Model MAE {nd_mae:.2f} L vs Baseline MAE {b_nd_mae:.2f} L)."
            )
    else:
        comparison_note = (
            "Same-day-last-week baseline had insufficient lag-7 observations in the test window for comparison."
        )

    if artifact_path is not None:
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(pipeline, artifact_path)

    return TrainingResult(
        pipeline=pipeline,
        train_start_date=distinct_dates[0],
        train_end_date=distinct_dates[split_idx - 1],
        test_start_date=test_dates[0],
        test_end_date=test_dates[-1],
        train_rows=len(train_df),
        test_rows=len(test_df),
        next_day=next_day_metrics,
        seven_day=seven_day_metrics,
        thirty_day=thirty_day_metrics,
        beats_baseline=beats_baseline,
        baseline_comparison_note=comparison_note,
        r2_explanation=explain_r2(nd_r2),
    )


def load_pipeline(artifact_path: Path) -> Optional[Pipeline]:
    if artifact_path and artifact_path.exists():
        return joblib.load(artifact_path)
    return None
