"""
export.py  -  STAGE 4: exporting data
=====================================
    predict()           predictions for every row
    evaluate()          measures of fit
    plot_predictions()  ground truth vs. prediction overlays
    write_outputs()     persist model, tables, metrics and plots
    predict_image()     classify EVERY pixel of a bare image -> georeferenced prediction map files
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    classification_report,
    cohen_kappa_score,
    confusion_matrix,
    f1_score,
)

try:
    import rasterio
    from rasterio.enums import Resampling
except ImportError as exc:  # pragma: no cover
    raise ImportError("pixel_pipeline needs rasterio:  pip install rasterio") from exc

from .common import ImageAccessError, PipelineError, log
from .ml_engine import ModelBundle, TrainingResult
from .preparation import ImageRegistry, ImageSource, iter_windows, read_block_features


def predict(bundle: ModelBundle, features_df: pd.DataFrame,
            split: pd.Series | None = None) -> pd.DataFrame:
    """Predictions for every row: ids, pixel position, true label (if any), predicted label/name,
    confidence (max class probability) and a `correct` flag."""
    X = features_df[bundle.feature_columns].to_numpy(float)
    proba = bundle.model.predict_proba(X)
    pred = bundle.model.classes_[proba.argmax(axis=1)]
    out = features_df[["image_id", "pixel_id", "xy", "x", "y", "label"]].copy().reset_index(drop=True)
    out["predicted_label"] = pred
    out["predicted_name"] = [bundle.label_map.get(int(p), str(p)) for p in pred]
    out["confidence"] = proba.max(axis=1)
    out["correct"] = (out["label"] == out["predicted_label"]).astype("boolean")
    if split is not None:
        if isinstance(split.index, pd.MultiIndex):
            split_df = split.rename_axis(["image_id", "pixel_id"]).reset_index()
            out = out.merge(split_df, on=["image_id", "pixel_id"], how="left")
        else:
            out["split"] = split.to_numpy()
    return out


def evaluate(preds_df: pd.DataFrame, label_map: Mapping[int, str]) -> dict[str, Any]:
    """Measures of fit on rows that have a true label. Empty dict if none."""
    d = preds_df[preds_df["label"].notna()]
    if d.empty:
        return {}
    y_true, y_pred = d["label"].astype(int).to_numpy(), d["predicted_label"].astype(int).to_numpy()
    labels = sorted(set(y_true) | set(y_pred))
    names = [label_map.get(i, str(i)) for i in labels]
    return {
        "n_samples": int(len(d)),
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "balanced_accuracy": float(balanced_accuracy_score(y_true, y_pred)),
        "macro_f1": float(f1_score(y_true, y_pred, average="macro", zero_division=0)),
        "weighted_f1": float(f1_score(y_true, y_pred, average="weighted", zero_division=0)),
        "cohen_kappa": float(cohen_kappa_score(y_true, y_pred)),
        "per_class": classification_report(y_true, y_pred, labels=labels, target_names=names,
                                           output_dict=True, zero_division=0),
        "confusion_matrix": pd.DataFrame(confusion_matrix(y_true, y_pred, labels=labels),
                                         index=[f"true_{n}" for n in names],
                                         columns=[f"pred_{n}" for n in names]),
    }


def plot_predictions(preds_df: pd.DataFrame, image: ImageSource, image_id: Any,
                     label_map: Mapping[int, str], *, max_size: int = 1500, point_size: float = 8,
                     save_path: str | Path | None = None):
    """
    Overlay points on the image: ground truth (left, when labels exist) vs. prediction (right).
    Misclassified points get a black 'x'.  Returns the matplotlib Figure.
    """
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D

    d = preds_df[preds_df["image_id"] == image_id]
    if d.empty:
        raise PipelineError(f"No predictions for image_id={image_id!r}")
    rgb = image.read_rgb_preview(max_size)
    ids = sorted(label_map)
    cmap = plt.get_cmap("tab10")
    color_of = {i: cmap(k % 10) for k, i in enumerate(ids)}
    px, py = d["x"].to_numpy() + 0.5, d["y"].to_numpy() + 0.5     # pixel centres, full-res coords
    has_truth = d["label"].notna().any()

    fig, axes = plt.subplots(1, 2 if has_truth else 1, figsize=(14 if has_truth else 7, 7), squeeze=False)
    axes = axes[0]
    for ax in axes:
        ax.imshow(rgb, extent=(0, image.width, image.height, 0))
        ax.set_xticks([]); ax.set_yticks([])

    if has_truth:
        t = d["label"].astype("Int64")
        axes[0].scatter(px, py, s=point_size, linewidths=0, alpha=0.8,
                        c=[color_of.get(int(v), "white") if pd.notna(v) else "white" for v in t])
        axes[0].set_title("Ground truth")
    pred_ax = axes[-1]
    pred_ax.scatter(px, py, s=point_size, linewidths=0, alpha=0.8,
                    c=[color_of.get(int(v), "white") for v in d["predicted_label"]])
    wrong = d["correct"].fillna(True).eq(False).to_numpy()
    if wrong.any():
        pred_ax.scatter(px[wrong], py[wrong], marker="x", s=point_size * 1.5, c="black", linewidths=0.6)
    pred_ax.set_title(f"Predicted  ({int(wrong.sum())} of {len(d)} misclassified)" if has_truth
                      else "Predicted")

    handles = [Line2D([0], [0], marker="o", ls="", color=color_of[i], label=label_map[i]) for i in ids]
    if wrong.any():
        handles.append(Line2D([0], [0], marker="x", ls="", color="black", label="misclassified"))
    fig.legend(handles=handles, loc="lower center", ncol=len(handles), frameon=False)
    fig.suptitle(f"image: {image_id}")
    fig.tight_layout(rect=(0, 0.05, 1, 0.96))
    if save_path:
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(save_path, dpi=150)
    return fig


def _json_default(o: Any):
    """Convert NumPy and pandas objects to JSON-serializable values."""
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, pd.DataFrame):
        return o.to_dict()
    return str(o)


def _write_metrics(metrics: dict[str, Any], out: Path) -> None:
    """Serialize split metrics and confusion matrices for evaluation output."""
    serialisable = {}
    for split_name, m in metrics.items():
        m = dict(m)
        cm = m.pop("confusion_matrix", None)
        if cm is not None:
            cm.to_csv(out / f"confusion_matrix_{split_name}.csv")
        serialisable[split_name] = m
    (out / "metrics.json").write_text(json.dumps(serialisable, indent=2, default=_json_default))


def write_outputs(
    out: Path,
    *,
    training: TrainingResult,
    features: pd.DataFrame,
    predictions: pd.DataFrame,
    rejects: pd.DataFrame,
    metrics: dict[str, Any],
    registry: ImageRegistry,
    label_map: Mapping[int, str],
    make_plots: bool = True,
) -> None:
    """Persist the model, tables, metrics and (optionally) prediction plots to `out`."""
    out.mkdir(parents=True, exist_ok=True)
    training.bundle.save(out / "model.joblib")
    features.to_csv(out / "features.csv", index=False)
    predictions.to_csv(out / "predictions.csv", index=False)
    rejects.to_csv(out / "rejected_rows.csv", index=False)
    training.feature_importances.to_csv(out / "feature_importances.csv", header=["importance"])
    _write_metrics(metrics, out)
    if training.summary:
        (out / "training_summary.json").write_text(
            json.dumps(training.summary, indent=2, default=_json_default))
    if training.tuning_results is not None:
        training.tuning_results.to_csv(out / "tuning_results.csv", index=False)
    if make_plots:
        import matplotlib.pyplot as plt
        for image_id in predictions["image_id"].unique():
            try:
                fig = plot_predictions(predictions, registry.get(image_id), image_id, label_map,
                                       save_path=out / "plots" / f"{image_id}_predictions.png")
                plt.close(fig)
            except PipelineError as exc:
                log.warning("Plot skipped for %r: %s", image_id, exc)
    log.info("Outputs written to %s", out.resolve())


# ======================================================================================
# Prediction maps for a bare image (no labels / points needed)
# ======================================================================================
NODATA_CLASS = -1   # value in the class raster for nodata pixels (no prediction)


@dataclass
class ImagePrediction:
    """Everything the verification team needs to draw a prediction map for one image."""
    image_id: Any
    class_raster: Path               # GeoTIFF, int16: predicted class id per pixel (-1 = nodata)
    confidence_raster: Path          # GeoTIFF, float32: max class probability per pixel (NaN = nodata)
    legend_csv: Path                 # class_id, class_name, color_hex
    summary_csv: Path                # pixel counts / percentages per class
    preview_png: Path | None         # ready-made figure (image | classes | confidence)
    class_counts: dict[str, int]
    class_map: np.ndarray | None = None        # only when return_arrays=True
    confidence_map: np.ndarray | None = None   # only when return_arrays=True


def class_colors(label_map: Mapping[int, str]) -> dict[int, str]:
    """Hex colour per class id (same palette plot_predictions uses)."""
    import matplotlib.pyplot as plt
    from matplotlib.colors import to_hex
    cmap = plt.get_cmap("tab10")
    return {i: to_hex(cmap(k % 10)) for k, i in enumerate(sorted(label_map))}


def render_prediction_map(image: ImageSource, class_path: Path, confidence_path: Path,
                          label_map: Mapping[int, str], save_path: Path, *,
                          max_size: int = 1500, alpha: float = 0.55) -> None:
    """Figure with three panels: the image, the predicted classes overlaid, and confidence.
    Rasters are read back downsampled, so this is safe for large images."""
    import matplotlib.pyplot as plt
    from matplotlib.colors import to_rgba
    from matplotlib.lines import Line2D

    rgb = image.read_rgb_preview(max_size)
    h, w = rgb.shape[:2]
    with rasterio.open(class_path) as ds:
        cls = ds.read(1, out_shape=(h, w), resampling=Resampling.nearest)
    with rasterio.open(confidence_path) as ds:
        conf = ds.read(1, out_shape=(h, w), resampling=Resampling.nearest)

    colors = class_colors(label_map)
    overlay = np.zeros((h, w, 4), dtype=float)
    for cid, hex_color in colors.items():
        overlay[cls == cid] = to_rgba(hex_color, 1.0)
    overlay[cls == NODATA_CLASS, 3] = 0.0

    fig, axes = plt.subplots(1, 3, figsize=(21, 7))
    axes[0].imshow(rgb); axes[0].set_title("Image")
    axes[1].imshow(rgb); axes[1].imshow(overlay, alpha=alpha); axes[1].set_title("Predicted classes")
    im = axes[2].imshow(np.ma.masked_invalid(conf), cmap="viridis", vmin=0, vmax=1)
    axes[2].set_title("Confidence")
    fig.colorbar(im, ax=axes[2], fraction=0.046, pad=0.02)
    for ax in axes:
        ax.set_xticks([]); ax.set_yticks([])
    handles = [Line2D([0], [0], marker="s", ls="", color=colors[i], label=label_map[i])
               for i in sorted(label_map)]
    fig.legend(handles=handles, loc="lower center", ncol=len(handles), frameon=False)
    fig.suptitle(f"Prediction map: {save_path.stem.replace('_prediction_map', '')}")
    fig.tight_layout(rect=(0, 0.05, 1, 0.95))
    save_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(save_path, dpi=150)
    plt.close(fig)


def predict_image(bundle: ModelBundle, image: ImageSource, image_id: Any, output_dir: str | Path, *,
                  block_size: int = 512, make_preview: bool = True,
                  return_arrays: bool = False) -> ImagePrediction:
    """
    Classify every pixel of a bare image (no labels, no points) with a trained model.

    The image is processed in `block_size` x `block_size` tiles, so memory stays small and
    results are streamed straight to disk. Files written to `output_dir`:
      <id>_classes.tif          int16 GeoTIFF, same CRS/transform/size as the image (-1 = nodata)
      <id>_confidence.tif       float32 GeoTIFF, max class probability (NaN = nodata)
      <id>_legend.csv           class_id, class_name, color_hex
      <id>_class_summary.csv    pixel count and percentage per class
      <id>_prediction_map.png   ready-made figure (when make_preview)
    """
    cols = bundle.feature_columns
    if any(c in ("NIR", "NDVI") for c in cols) and "NIR" not in image.band_map:
        raise ImageAccessError(f"Model was trained with NIR/NDVI but {image.path.name} has no NIR band in band_map.")

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.-]+", "_", str(image_id))
    class_path, conf_path = out / f"{safe}_classes.tif", out / f"{safe}_confidence.tif"
    profile = dict(driver="GTiff", height=image.height, width=image.width, count=1,
                   crs=image.crs, transform=image.transform, compress="deflate")

    counts: dict[int, int] = {}
    with rasterio.open(class_path, "w", dtype="int16", nodata=NODATA_CLASS, **profile) as cds, \
         rasterio.open(conf_path, "w", dtype="float32", nodata=np.nan, **profile) as pds:
        for window in iter_windows(image, block_size):
            feats, valid = read_block_features(image, window)
            cls = np.full(valid.shape, NODATA_CLASS, dtype="int16")
            conf = np.full(valid.shape, np.nan, dtype="float32")
            if valid.any():
                X = np.column_stack([feats[c][valid] for c in cols])
                proba = bundle.model.predict_proba(X)
                best = proba.argmax(axis=1)
                cls[valid] = bundle.model.classes_[best]
                conf[valid] = proba[np.arange(len(best)), best]
                ids, n = np.unique(cls[valid], return_counts=True)
                for i, k in zip(ids.tolist(), n.tolist()):
                    counts[i] = counts.get(i, 0) + k
            cds.write(cls, 1, window=window)
            pds.write(conf, 1, window=window)

    label_map = bundle.label_map
    colors = class_colors(label_map)
    legend_path, summary_path = out / f"{safe}_legend.csv", out / f"{safe}_class_summary.csv"
    pd.DataFrame({"class_id": sorted(label_map),
                  "class_name": [label_map[i] for i in sorted(label_map)],
                  "color_hex": [colors[i] for i in sorted(label_map)]}).to_csv(legend_path, index=False)
    total = sum(counts.values())
    summary = pd.DataFrame({
        "class_id": sorted(counts),
        "class_name": [label_map.get(i, str(i)) for i in sorted(counts)],
        "pixel_count": [counts[i] for i in sorted(counts)],
    })
    summary["percent"] = (100 * summary["pixel_count"] / total).round(3) if total else 0.0
    summary.to_csv(summary_path, index=False)

    png_path = out / f"{safe}_prediction_map.png" if make_preview else None
    if png_path is not None:
        render_prediction_map(image, class_path, conf_path, label_map, png_path)

    class_map = conf_map = None
    if return_arrays:
        with rasterio.open(class_path) as ds:
            class_map = ds.read(1)
        with rasterio.open(conf_path) as ds:
            conf_map = ds.read(1)
    log.info("Prediction map for %r written to %s (%d pixels classified)", image_id, out.resolve(), total)
    return ImagePrediction(image_id, class_path, conf_path, legend_path, summary_path, png_path,
                           {label_map.get(i, str(i)): c for i, c in counts.items()},
                           class_map, conf_map)
