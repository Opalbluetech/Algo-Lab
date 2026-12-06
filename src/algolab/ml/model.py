"""Trade-quality model: estimates P(win) for a signal from features known at the signal bar.
Used as a filter: a trade is taken only when the probability reaches the strategy's ml_threshold."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import joblib
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from algolab.ml.features import FEATURES
from algolab.profile import ROOT

MODEL_FILE: Path = ROOT / "models" / "trade_filter.joblib"
MIN_TRADES = 60


def dataset(trades: pd.DataFrame, feats_by_symbol: dict[str, pd.DataFrame]):
    """X indexed like `trades`, y = 1 for winning trades. Rows with missing features are dropped."""
    if trades.empty:
        return pd.DataFrame(columns=FEATURES), pd.Series(dtype=int)
    parts = []
    for sym, g in trades.groupby("symbol"):
        f = feats_by_symbol[sym].reindex(pd.to_datetime(g["signal_time"]))
        f.index = g.index
        parts.append(f)
    X = pd.concat(parts).sort_index()[FEATURES]
    X = X[X.notna().all(axis=1)]
    y = (trades.loc[X.index, "pnl"] > 0).astype(int)
    return X, y


def fit(X: pd.DataFrame, y: pd.Series):
    if len(X) < MIN_TRADES or y.nunique() < 2:
        raise ValueError(f"need at least {MIN_TRADES} trades with both outcomes to fit")
    return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200,
                                          l2_regularization=1.0, random_state=0).fit(X[FEATURES], y)


def proba(model, X: pd.DataFrame):
    return model.predict_proba(X[FEATURES])[:, 1]


class ModelIntegrityError(RuntimeError):
    """The model file does not match its checksum (or the checksum is missing). joblib unpickles the file,
    so a model nobody approved must never be loaded."""


def checksum_file() -> Path:
    return MODEL_FILE.with_name(MODEL_FILE.name + ".sha256")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(model) -> None:
    """Write the model and its SHA-256, each through a temp file and a rename, so a crash never leaves a
    half-written file. A crash between the two renames leaves a mismatch, and load() then refuses the model."""
    MODEL_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = MODEL_FILE.with_suffix(".tmp")
    joblib.dump(model, tmp)
    os.replace(tmp, MODEL_FILE)
    sums = checksum_file()
    tmp_sums = sums.with_suffix(".tmp")
    tmp_sums.write_text(_digest(MODEL_FILE) + "\n", encoding="utf-8")
    os.replace(tmp_sums, sums)


def remove() -> None:
    """Remove the model and its checksum together."""
    MODEL_FILE.unlink(missing_ok=True)
    checksum_file().unlink(missing_ok=True)


def load():
    """None when there is no model file. Otherwise the file must match its checksum, or ModelIntegrityError."""
    if not MODEL_FILE.exists():
        return None
    sums = checksum_file()
    if not sums.exists():
        raise ModelIntegrityError(f"{MODEL_FILE.name} has no checksum file: refusing to load it")
    expected = sums.read_text(encoding="utf-8").strip()
    if _digest(MODEL_FILE) != expected:
        raise ModelIntegrityError(f"{MODEL_FILE.name} does not match its checksum: refusing to load it")
    return joblib.load(MODEL_FILE)
