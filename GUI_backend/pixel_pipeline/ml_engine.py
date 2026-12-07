"""
ml_engine.py  -  STAGE 3: ML engine
===================================
    train_random_forest()   RandomForestClassifier + leakage-aware splitting
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import GroupKFold, GroupShuffleSplit, RandomizedSearchCV, train_test_split

from .common import (
    DEFAULT_LABEL_MAP,
    FEATURE_COLUMNS,
    EmptyDataError,
    PipelineError,
    log,
)


@dataclass
class ModelBundle:
    """Everything needed to reuse a trained model later."""
    model: RandomForestClassifier
    feature_columns: list[str]
    label_map: dict[int, str]

    def save(self, path: str | Path) -> None:
        """Persist the complete model bundle for later prediction."""
        joblib.dump(self, path)

    @staticmethod
    def load(path: str | Path) -> "ModelBundle":
        """Restore a previously saved model bundle."""
        return joblib.load(path)


PRESETS: dict[str, dict[str, Any]] = {
    "fast":     dict(n_estimators=100, max_depth=20, min_samples_leaf=3),
    "default":  dict(n_estimators=300),
    "accurate": dict(n_estimators=600, max_features="sqrt", min_samples_leaf=1),
}

DEFAULT_PARAM_GRID: dict[str, list] = {
    "n_estimators": [100, 200, 300, 500],
    "max_depth": [None, 10, 20, 40],
    "min_samples_leaf": [1, 2, 5, 10],
    "max_features": ["sqrt", "log2", 0.5],
}


@dataclass
class TrainingConfig:
    """
    Choices about WHAT the model learns from and HOW. Every field is optional.

    Input selection
      features          only these feature columns, e.g. ["R","G","B","NIR"]  (None = all available)
      exclude_features  drop these columns, e.g. ["grayscale"]                 (ignored if `features` set)
      classes           train only on these class ids, e.g. [1, 3]             (None = all)
      max_per_class     cap training rows per class (random sample, TRAIN portion only), so one
                        huge class (e.g. water) cannot dominate; test rows are never thinned
      test_images       image_ids (tile ids) to hold out as the test set, instead of a random split
    Hyperparameters
      preset            "fast" | "default" | "accurate"  (starting values)
      rf_params         any RandomForestClassifier argument; overrides the preset
    Tuning (optional automatic search; uses the TRAIN portion only, grouped by spatial block)
      tune              True to search for good hyperparameters before the final fit
      param_grid        dict name -> list of values   (None = DEFAULT_PARAM_GRID)
      tune_n_iter, tune_cv, tune_scoring, tune_max_samples
    """
    features: list[str] | None = None
    exclude_features: list[str] | None = None
    classes: list[int] | None = None
    max_per_class: int | None = None
    test_images: list[Any] | None = None
    preset: str = "default"
    rf_params: dict[str, Any] | None = None
    tune: bool = False
    param_grid: dict[str, list] | None = None
    tune_n_iter: int = 12
    tune_cv: int = 3
    tune_scoring: str = "balanced_accuracy"
    tune_max_samples: int = 20000
    random_state: int = 42


@dataclass
class TrainingResult:
    bundle: ModelBundle
    split: pd.Series                 # 'train' / 'test' for each row of the feature table
    feature_importances: pd.Series
    config: TrainingConfig | None = None
    tuning_results: pd.DataFrame | None = None   # one row per hyperparameter combination tried
    best_params: dict[str, Any] | None = None
    summary: dict[str, Any] = field(default_factory=dict)   # what was actually used


def select_feature_columns(df: pd.DataFrame) -> list[str]:
    """Feature columns that actually contain data (e.g. NIR/NDVI are dropped for RGB-only imagery)."""
    return [c for c in FEATURE_COLUMNS if c in df.columns and df[c].notna().any()]


def split_train_test(df: pd.DataFrame, *, strategy: str = "auto", test_size: float = 0.25,
                     block_size: int = 64, random_state: int = 42):
    """
    Return (train_idx, test_idx) as positional index arrays.

    Pixels inside one polygon are highly correlated, so a plain random split leaks information
    and inflates accuracy.  Strategies:
      'image'          hold out whole images        (used by 'auto' when >= 3 images)
      'spatial_block'  hold out block_size x block_size px tiles (used by 'auto' otherwise)
      'random'         stratified random split (optimistic; use only for quick checks)
    Falls back to 'random' with a warning when there are too few groups.
    """
    if strategy == "auto":
        strategy = "image" if df["image_id"].nunique() >= 3 else "spatial_block"
    if strategy not in {"image", "spatial_block", "random"}:
        raise ValueError(f"Unknown split strategy {strategy!r}")

    if strategy != "random":
        if strategy == "image":
            groups = df["image_id"].astype(str).to_numpy()
        else:
            groups = (df["image_id"].astype(str) + "_" + (df["x"] // block_size).astype(str)
                      + "_" + (df["y"] // block_size).astype(str)).to_numpy()
        if len(np.unique(groups)) >= 4:
            gss = GroupShuffleSplit(n_splits=1, test_size=test_size, random_state=random_state)
            return next(gss.split(df, groups=groups))
        log.warning("Only %d '%s' groups; falling back to a stratified random split "
                    "(accuracy will be optimistic).", len(np.unique(groups)), strategy)

    idx, y = np.arange(len(df)), df["label"].astype(int).to_numpy()
    try:
        return train_test_split(idx, test_size=test_size, stratify=y, random_state=random_state)
    except ValueError:
        log.warning("Stratified split impossible (a class has < 2 samples); using unstratified.")
        return train_test_split(idx, test_size=test_size, random_state=random_state)


def _block_groups(df: pd.DataFrame, block_size: int) -> np.ndarray:
    """Group samples by image and block index for spatial train/test splitting."""
    return (df["image_id"].astype(str) + "_" + (df["x"] // block_size).astype(str)
            + "_" + (df["y"] // block_size).astype(str)).to_numpy()


def _resolve_features(labelled: pd.DataFrame, cfg: TrainingConfig) -> list[str]:
    """Select configured features that exist and contain usable training data."""
    available = select_feature_columns(labelled)
    if cfg.features is not None:
        bad = [c for c in cfg.features if c not in available]
        if bad:
            raise PipelineError(f"Requested features {bad} are not available. "
                                f"Available (with data): {available}")
        cols = [c for c in FEATURE_COLUMNS if c in cfg.features]     # keep canonical order
    else:
        bad = [c for c in (cfg.exclude_features or []) if c not in FEATURE_COLUMNS]
        if bad:
            raise PipelineError(f"Unknown feature(s) to exclude: {bad}. Known: {list(FEATURE_COLUMNS)}")
        cols = [c for c in available if c not in set(cfg.exclude_features or [])]
    if not cols:
        raise PipelineError("No feature columns left after applying the feature selection.")
    return cols


def train_random_forest(
    features_df: pd.DataFrame,
    *,
    label_map: Mapping[int, str] | None = None,
    split: str = "auto",
    test_size: float = 0.25,
    block_size: int = 64,
    rf_params: Mapping[str, Any] | None = None,
    random_state: int = 42,
    config: TrainingConfig | None = None,
) -> TrainingResult:
    """
    Fit a RandomForestClassifier on the train portion of the labelled rows.

    `config` (TrainingConfig) selects features, classes, sampling and hyperparameters / tuning.
    Hyperparameter precedence (later wins): built-in defaults < preset < config.rf_params < rf_params.
    """
    cfg = config or TrainingConfig()
    random_state = cfg.random_state if config is not None else random_state
    label_map = dict(label_map or DEFAULT_LABEL_MAP)
    labelled = features_df[features_df["label"].notna()].reset_index(drop=True)
    if labelled.empty:
        raise EmptyDataError("No labelled rows available for training.")

    # --- class selection ---------------------------------------------------------------
    if cfg.classes is not None:
        keep = {int(c) for c in cfg.classes}
        absent = keep - set(labelled["label"].astype(int))
        if absent:
            raise PipelineError(f"Requested classes {sorted(absent)} have no labelled rows.")
        labelled = labelled[labelled["label"].astype(int).isin(keep)].reset_index(drop=True)
    if labelled["label"].nunique() < 2:
        raise PipelineError("Need at least two distinct classes to train a classifier.")

    cols = _resolve_features(labelled, cfg)

    # --- train / test split ------------------------------------------------------------
    if cfg.test_images is not None:
        test_ids = {str(i) for i in cfg.test_images}
        is_test = labelled["image_id"].astype(str).isin(test_ids).to_numpy()
        if not is_test.any():
            raise PipelineError(f"test_images {sorted(test_ids)} match no rows. Image ids present: "
                                f"{sorted(labelled['image_id'].astype(str).unique())[:10]}")
        if is_test.all():
            raise PipelineError("test_images covers every row; nothing left to train on.")
        tr, te = np.flatnonzero(~is_test), np.flatnonzero(is_test)
    else:
        tr, te = split_train_test(labelled, strategy=split, test_size=test_size,
                                  block_size=block_size, random_state=random_state)
    y = labelled["label"].astype(int).to_numpy()
    for name, idx_set in (("train", tr), ("test", te)):
        missing = set(y) - set(y[idx_set])
        if missing:
            log.warning("Classes %s are absent from the %s split.", sorted(missing), name)

    # --- cap rows per class (train portion only) ---------------------------------------
    n_before = int(len(tr))
    if cfg.max_per_class is not None:
        rng = np.random.default_rng(random_state)
        kept = []
        for c in np.unique(y[tr]):
            idx = tr[y[tr] == c]
            if len(idx) > cfg.max_per_class:
                idx = rng.choice(idx, cfg.max_per_class, replace=False)
            kept.append(idx)
        tr_fit = np.sort(np.concatenate(kept))
    else:
        tr_fit = tr

    # --- hyperparameters ---------------------------------------------------------------
    if cfg.preset not in PRESETS:
        raise PipelineError(f"Unknown preset {cfg.preset!r}; choose from {list(PRESETS)}")
    params = dict(n_estimators=300, class_weight="balanced_subsample", n_jobs=-1,
                  random_state=random_state)
    params.update(PRESETS[cfg.preset])
    params.update(cfg.rf_params or {})
    params.update(rf_params or {})

    X_tr, y_tr = labelled.loc[tr_fit, cols].to_numpy(float), y[tr_fit]

    # --- optional tuning (train portion only, grouped CV so neighbours don't leak) ------
    tuning_df, best = None, None
    if cfg.tune:
        grid = dict(cfg.param_grid or DEFAULT_PARAM_GRID)
        for k in grid:                       # the grid wins over fixed values for the same key
            params.pop(k, None)
        groups = _block_groups(labelled.loc[tr_fit].reset_index(drop=True), block_size)
        n_splits = min(cfg.tune_cv, len(np.unique(groups)))
        if n_splits < 2:
            log.warning("Tuning skipped: need at least 2 spatial groups in the training data.")
            params.update({k: v[0] for k, v in grid.items()})
        else:
            sub = np.arange(len(tr_fit))
            if len(sub) > cfg.tune_max_samples:
                sub = np.sort(np.random.default_rng(random_state).choice(
                    sub, cfg.tune_max_samples, replace=False))
            n_combos = int(np.prod([len(v) for v in grid.values()]))
            search = RandomizedSearchCV(
                RandomForestClassifier(**{**params, "n_jobs": 1}),
                grid, n_iter=min(cfg.tune_n_iter, n_combos), cv=GroupKFold(n_splits=n_splits),
                scoring=cfg.tune_scoring, n_jobs=params.get("n_jobs", -1),
                random_state=random_state, refit=False, error_score="raise")
            log.info("Tuning: %d combinations x %d folds on %d rows ...",
                     min(cfg.tune_n_iter, n_combos), n_splits, len(sub))
            search.fit(X_tr[sub], y_tr[sub], groups=groups[sub])
            r = pd.DataFrame(search.cv_results_)
            keep_cols = ["rank_test_score", "mean_test_score", "std_test_score"] + \
                        [c for c in r.columns if c.startswith("param_")]
            tuning_df = r[keep_cols].sort_values("rank_test_score").reset_index(drop=True)
            best = {k: (v.item() if hasattr(v, "item") else v) for k, v in search.best_params_.items()}
            params.update(best)
            log.info("Best params: %s (%s=%.4f)", best, cfg.tune_scoring, search.best_score_)

    model = RandomForestClassifier(**params).fit(X_tr, y_tr)

    split_col = pd.Series("train", index=labelled.index, name="split")
    split_col.iloc[te] = "test"
    split_series = pd.Series(
        split_col.to_numpy(),
        index=pd.MultiIndex.from_frame(labelled[["image_id", "pixel_id"]]),
        name="split",
    )
    classes_used = sorted(int(c) for c in np.unique(y))
    summary = {
        "features": cols,
        "classes": {c: label_map.get(c, str(c)) for c in classes_used},
        "rows_train_before_cap": n_before, "rows_train_used": int(len(tr_fit)), "rows_test": int(len(te)),
        "train_rows_per_class": {label_map.get(int(c), str(c)): int((y_tr == c).sum()) for c in np.unique(y_tr)},
        "preset": cfg.preset, "tuned": bool(cfg.tune and tuning_df is not None),
        "hyperparameters": {k: v for k, v in params.items() if k != "n_jobs"},
        "best_params": best,
        "config": asdict(cfg),
    }
    return TrainingResult(
        bundle=ModelBundle(model, cols, label_map),
        split=split_series,
        feature_importances=pd.Series(model.feature_importances_, index=cols).sort_values(ascending=False),
        config=cfg, tuning_results=tuning_df, best_params=best, summary=summary,
    )
