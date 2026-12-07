"""
predict_image.py
================
Apply an already-trained model (model.joblib from run_pipeline) to a BARE image
(no labels, no points) and produce a prediction image, a per-pixel prediction table and,
when reference labels are supplied, a confusion matrix.

Outputs (in `output_dir`)
-------------------------
<name>_classes.tif            uint8 GeoTIFF, same grid/CRS as the input. Pixel value = class id
                              (see label_map), 0 = nodata. A colormap is embedded so it opens
                              coloured in QGIS / ArcGIS.
<name>_confidence.tif         (optional) float32, max class probability per pixel.
<name>_prediction.png         Side-by-side preview: input RGB | predicted classes + legend.
<name>_pixel_predictions.csv  One row per classified pixel (see below). The data behind the map.
<name>_confusion_matrix.csv   Predicted vs. true class at the labelled pixels (only when `truth`
                              is given; a bare image has no labels, so nothing can be scored
                              without them).

pixel_predictions.csv columns
-----------------------------
pixel_id          row * image_width + col  (same numbering as the training CSV)
col, row          pixel position in the image (col = x, row = y; 0-based)
easting, northing pixel-centre coordinates in the image's CRS (pixel units if it has no CRS)
predicted_label   class id        predicted_name   class name        confidence   0..1

A whole image has hundreds of millions of pixels, so by default the table is thinned
automatically to about `max_table_rows` rows by keeping every k-th pixel in both directions
(k is logged). Pass table_stride=1 to write EVERY pixel (can be tens of GB), or a bigger number
to thin further. The rasters always cover every pixel.

Usage
-----
    from predict_image import predict_image
    res = predict_image("pipeline_output/model.joblib", "new_scene.tif")

    # with reference labels -> also writes the confusion matrix
    res = predict_image("siouxfalls_output/model.joblib", "scene.tif",
                        truth="SiouxFalls_pipeline_input.csv", truth_image_id="img_302d04704c",
                        source_crs="EPSG:26914")

    # or from the command line
    python predict_image.py pipeline_output/model.joblib new_scene.tif -o predictions

Notes
-----
* Features are computed exactly as in build_feature_dataframe (R, G, B, grayscale, NDVI, NIR),
  and only the columns in bundle.feature_columns are fed to the model.
* The image must be radiometrically comparable to the training imagery: same band order
  (pass `band_map` if it differs), same data type / value scale, similar sensor and season.
* The image is processed in tiles, so large rasters do not need to fit in memory.
* Confusion-matrix honesty: if the labelled points were also used to TRAIN the model, the matrix
  is optimistic. Pass truth_split_file (the predictions.csv written by run_pipeline) together
  with truth_split="test" to score only the points that were held out of training.
"""

from __future__ import annotations

import argparse
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd
from sklearn.metrics import accuracy_score, balanced_accuracy_score, confusion_matrix

import rasterio
from rasterio.enums import Resampling
from rasterio.windows import Window

from pixel_pipeline.common import (
    DEFAULT_BAND_MAP,
    ImageAccessError,
    PipelineError,
    BAND_NAMES as _BAND_NAMES,
    encode_labels,
)
from pixel_pipeline.extraction import _parse_coordinate
from pixel_pipeline.ml_engine import ModelBundle
from pixel_pipeline.preparation import ImageSource, coords_to_pixels

log = logging.getLogger("predict_image")

NODATA_CLASS = 0
_TABLE_COLUMNS = ["pixel_id", "col", "row", "easting", "northing",
                  "predicted_label", "predicted_name", "confidence"]


@dataclass
class PredictionResult:
    class_raster: Path
    confidence_raster: Path | None
    preview_png: Path | None
    class_counts: dict[str, int]      # pixels per class name
    n_valid: int
    n_nodata: int
    pixel_table: Path | None = None           # <name>_pixel_predictions.csv
    n_table_rows: int = 0
    table_stride: int = 1                     # 1 = every pixel, k = every k-th in each direction
    confusion_matrix: Path | None = None      # <name>_confusion_matrix.csv
    n_truth_scored: int = 0                   # labelled pixels that went into the matrix
    n_truth_unscored: int = 0                 # labelled pixels with no prediction (nodata)


# --------------------------------------------------------------------------------------
# Feature computation for a whole block of pixels (mirrors build_feature_dataframe)
# --------------------------------------------------------------------------------------
def _block_features(ds, win: Window, band_map: Mapping[str, int], nodata: float | None):
    """Read one window and return (feature dict of (h, w) arrays, invalid mask (h, w))."""
    present = [b for b in _BAND_NAMES if b in band_map]
    data = ds.read([band_map[b] for b in present], window=win).astype("float64")
    h, w = data.shape[1:]

    vals = {b: np.full((h, w), np.nan) for b in _BAND_NAMES}
    for k, b in enumerate(present):
        vals[b] = data[k]

    stack = np.stack([vals[b] for b in present])
    invalid = np.isnan(stack).any(axis=0)
    if nodata is not None and not np.isnan(nodata):
        invalid |= (stack == nodata).all(axis=0)
    invalid |= ds.dataset_mask(window=win) == 0          # honours nodata / alpha / masks

    R, G, B, NIR = (vals[b] for b in _BAND_NAMES)
    with np.errstate(divide="ignore", invalid="ignore"):
        denom = NIR + R
        ndvi = (NIR - R) / denom
    ndvi = np.where(denom == 0, 0.0, ndvi)               # NaN stays NaN when there is no NIR band

    feats = {"R": R, "G": G, "B": B, "grayscale": 0.299 * R + 0.587 * G + 0.114 * B,
             "NDVI": ndvi, "NIR": NIR}
    return feats, invalid


def _tiles(width: int, height: int, size: int):
    """Yield tile windows that cover a raster edge-to-edge."""
    for y in range(0, height, size):
        for x in range(0, width, size):
            yield Window(x, y, min(size, width - x), min(size, height - y))


def class_colors(label_map: Mapping[int, str]) -> dict[int, tuple[int, int, int]]:
    """Same colours as plot_predictions (tab10 by sorted class id), as 0-255 RGB."""
    import matplotlib.pyplot as plt
    cmap = plt.get_cmap("tab10")
    return {i: tuple(int(255 * c) for c in cmap(k % 10)[:3]) for k, i in enumerate(sorted(label_map))}


# --------------------------------------------------------------------------------------
# Reference labels (for the confusion matrix)
# --------------------------------------------------------------------------------------
def _load_truth_pixels(truth, img: ImageSource, label_map: Mapping[int, str], *,
                       image_id=None, split_file=None, split=None,
                       coord_system: str = "auto", source_crs: Any = None):
    """
    Turn a table of labelled points (columns: coordinates, label; optionally image_id, pixel_id)
    into integer pixel positions of THIS image plus numeric class ids.
    Returns (xi, yi, label_ids, info). Unusable rows (bad coordinates, unknown labels, outside the
    image, several labels on one pixel) are dropped and counted in `info`.
    """
    df = truth.copy() if isinstance(truth, pd.DataFrame) else pd.read_csv(truth)
    for c in ("coordinates", "label"):
        if c not in df.columns:
            raise PipelineError(f"`truth` needs the columns 'coordinates' and 'label' (missing {c!r}).")
    n_in = len(df)

    if image_id is not None:
        if "image_id" not in df.columns:
            raise PipelineError("truth_image_id was given but `truth` has no 'image_id' column.")
        df = df[df["image_id"].astype(str) == str(image_id)]

    if (split_file is None) != (split is None):
        raise PipelineError("truth_split_file and truth_split must be given together.")
    if split_file is not None:
        if "pixel_id" not in df.columns:
            raise PipelineError("Selecting a split needs a 'pixel_id' column in `truth`.")
        sf = pd.read_csv(split_file, usecols=["pixel_id", "split"])
        keep = set(sf.loc[sf["split"] == split, "pixel_id"].astype(str))
        df = df[df["pixel_id"].astype(str).isin(keep)]
    n_selected = len(df)

    parsed = df["coordinates"].map(_parse_coordinate)
    lab = encode_labels(df["label"], label_map)
    ok = parsed.notna() & lab.notna()
    df, parsed, lab = df[ok], parsed[ok], lab[ok]
    if df.empty:
        raise PipelineError("No usable labelled points in `truth` (check image id, split and labels).")

    coords = np.array(parsed.tolist(), dtype=float)
    xi, yi, _ = coords_to_pixels(coords, img, coord_system=coord_system, source_crs=source_crs)
    t = pd.DataFrame({"xi": xi, "yi": yi, "lab": lab.astype(int).to_numpy()})
    inside = (t.xi >= 0) & (t.xi < img.width) & (t.yi >= 0) & (t.yi < img.height)
    t = t[inside].drop_duplicates(["xi", "yi", "lab"])
    t = t[~(t.groupby(["xi", "yi"])["lab"].transform("nunique") > 1)]
    if t.empty:
        raise PipelineError("None of the labelled points fall inside this image.")
    info = {"rows_in": n_in, "rows_selected": n_selected, "usable_pixels": len(t)}
    return t["xi"].to_numpy(), t["yi"].to_numpy(), t["lab"].to_numpy(), info


# --------------------------------------------------------------------------------------
# Main entry point
# --------------------------------------------------------------------------------------
def predict_image(
    model_path: str | Path | ModelBundle,
    image_path: str | Path,
    output_dir: str | Path = "predictions",
    *,
    band_map: Mapping[str, int] | None = None,
    nodata: float | None = None,
    tile_size: int = 1024,
    write_confidence: bool = True,
    make_preview: bool = True,
    preview_max_size: int = 1500,
    # per-pixel prediction table
    write_pixel_table: bool = True,
    table_stride: int | None = None,
    max_table_rows: int = 5_000_000,
    # reference labels -> confusion matrix
    truth: str | Path | pd.DataFrame | None = None,
    truth_image_id: Any = None,
    truth_split_file: str | Path | None = None,
    truth_split: str | None = None,
    coord_system: str = "auto",
    source_crs: Any = None,
) -> PredictionResult:
    """Classify every pixel of `image_path` with a saved model and write the prediction outputs."""
    bundle = model_path if isinstance(model_path, ModelBundle) else ModelBundle.load(model_path)
    classes = np.asarray(bundle.model.classes_)
    if classes.max() > 255 or classes.min() < 1:
        raise PipelineError("Class ids must be in 1..255 for the uint8 output (0 is reserved for nodata).")

    img = ImageSource(image_path, band_map or DEFAULT_BAND_MAP, nodata=nodata)

    # The model can only run if the bands it was trained on exist in this image.
    needs_nir = any(c in bundle.feature_columns for c in ("NIR", "NDVI"))
    if needs_nir and "NIR" not in img.band_map:
        raise ImageAccessError("Model uses NIR/NDVI but band_map has no NIR band for this image.")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(image_path).stem
    class_path = out_dir / f"{stem}_classes.tif"
    conf_path = out_dir / f"{stem}_confidence.tif" if write_confidence else None
    table_path = out_dir / f"{stem}_pixel_predictions.csv" if write_pixel_table else None
    cm_path = out_dir / f"{stem}_confusion_matrix.csv" if truth is not None else None

    base = dict(driver="GTiff", width=img.width, height=img.height, count=1,
                crs=img.crs, transform=img.transform, compress="lzw", BIGTIFF="IF_SAFER")
    colors = class_colors(bundle.label_map)
    lut = np.full(256, "unknown", dtype=object)                  # class id -> class name
    for i, n in bundle.label_map.items():
        if 0 <= int(i) < 256:
            lut[int(i)] = n

    # ---- how thick should the pixel table be? ---------------------------------------
    stride = 1
    if table_path is not None:
        n_pixels = img.width * img.height
        if table_stride is None:
            stride = max(1, math.ceil(math.sqrt(n_pixels / max(1, max_table_rows))))
            if stride > 1:
                log.info("Image has %.0f M pixels: thinning the pixel table to ~%d rows by keeping every "
                         "%dth pixel in each direction (table_stride=1 writes every pixel, ~%.0f GB).",
                         n_pixels / 1e6, n_pixels // stride ** 2, stride, n_pixels * 75 / 1e9)
        else:
            stride = max(1, int(table_stride))
            est_gb = (n_pixels // stride ** 2) * 75 / 1e9
            if est_gb > 5:
                log.warning("The pixel table will be roughly %.0f GB (table_stride=%d).", est_gb, stride)

    # ---- reference labels, grouped by tile so each tile only looks at its own points --
    truth_groups = None
    t_true: list[np.ndarray] = []
    t_pred: list[np.ndarray] = []
    if truth is not None:
        txi, tyi, tlab, tinfo = _load_truth_pixels(
            truth, img, bundle.label_map, image_id=truth_image_id, split_file=truth_split_file,
            split=truth_split, coord_system=coord_system, source_crs=source_crs)
        truth_groups = pd.DataFrame({"ty": tyi // tile_size, "tx": txi // tile_size}) \
            .groupby(["ty", "tx"]).indices
        log.info("Reference labels: %d of %d rows selected, %d usable labelled pixels",
                 tinfo["rows_selected"], tinfo["rows_in"], tinfo["usable_pixels"])

    counts = {int(c): 0 for c in classes}
    n_valid = n_nodata = n_rows = 0
    tr = img.transform

    table_fh = open(table_path, "w", newline="") if table_path is not None else None
    try:
        if table_fh is not None:
            table_fh.write(",".join(_TABLE_COLUMNS) + "\n")

        with rasterio.open(image_path) as src, \
                rasterio.open(class_path, "w", dtype="uint8", nodata=NODATA_CLASS, **base) as dst_c:
            dst_p = rasterio.open(conf_path, "w", dtype="float32", nodata=-1.0, **base) if conf_path else None
            try:
                for win in _tiles(img.width, img.height, tile_size):
                    feats, invalid = _block_features(src, win, img.band_map, img.nodata)
                    h, w = invalid.shape
                    row0, col0 = int(win.row_off), int(win.col_off)
                    X = np.stack([feats[c].ravel() for c in bundle.feature_columns], axis=1)
                    valid = ~invalid.ravel() & np.isfinite(X).all(axis=1)

                    cls_out = np.full(h * w, NODATA_CLASS, dtype=np.uint8)
                    conf_out = np.full(h * w, -1.0, dtype=np.float32)
                    if valid.any():
                        proba = bundle.model.predict_proba(X[valid])
                        pred = classes[proba.argmax(axis=1)]
                        cls_out[valid] = pred.astype(np.uint8)
                        conf_out[valid] = proba.max(axis=1).astype(np.float32)
                        for c, n in zip(*np.unique(pred, return_counts=True)):
                            counts[int(c)] += int(n)
                    n_valid += int(valid.sum())
                    n_nodata += int((~valid).sum())

                    cls2d, conf2d = cls_out.reshape(h, w), conf_out.reshape(h, w)

                    # -- per-pixel table: the data behind the map ------------------------
                    if table_fh is not None:
                        sel = valid.reshape(h, w)
                        if stride > 1:
                            rows_g = (row0 + np.arange(h))[:, None]
                            cols_g = (col0 + np.arange(w))[None, :]
                            sel = sel & (rows_g % stride == 0) & (cols_g % stride == 0)
                        rr, cc = np.nonzero(sel)
                        if rr.size:
                            row_g, col_g = rr + row0, cc + col0
                            xs, ys = col_g + 0.5, row_g + 0.5            # pixel centres
                            ids = cls2d[rr, cc]
                            pd.DataFrame({
                                "pixel_id": row_g.astype(np.int64) * img.width + col_g,
                                "col": col_g, "row": row_g,
                                "easting": tr.a * xs + tr.b * ys + tr.c,
                                "northing": tr.d * xs + tr.e * ys + tr.f,
                                "predicted_label": ids.astype(int),
                                "predicted_name": lut[ids],
                                "confidence": conf2d[rr, cc],
                            }).to_csv(table_fh, header=False, index=False, float_format="%.4f")
                            n_rows += int(rr.size)

                    # -- predictions at the labelled pixels inside this tile -------------
                    if truth_groups is not None:
                        pos = truth_groups.get((row0 // tile_size, col0 // tile_size))
                        if pos is not None:
                            t_true.append(tlab[pos])
                            t_pred.append(cls2d[tyi[pos] - row0, txi[pos] - col0])

                    dst_c.write(cls2d.reshape(1, h, w), window=win)
                    if dst_p:
                        dst_p.write(conf2d.reshape(1, h, w), window=win)
                    log.info("tile x=%d y=%d done (%d valid px)", win.col_off, win.row_off, valid.sum())
            finally:
                if dst_p:
                    dst_p.close()

            cmap = {NODATA_CLASS: (0, 0, 0, 0)}
            cmap.update({i: (*rgb, 255) for i, rgb in colors.items()})
            dst_c.write_colormap(1, cmap)
            dst_c.update_tags(**{f"class_{i}": n for i, n in bundle.label_map.items()})
    finally:
        if table_fh is not None:
            table_fh.close()

    # ---- confusion matrix ------------------------------------------------------------
    n_scored = n_unscored = 0
    if truth is not None:
        y_true = np.concatenate(t_true) if t_true else np.array([], dtype=int)
        y_pred = np.concatenate(t_pred) if t_pred else np.array([], dtype=int)
        scored = y_pred != NODATA_CLASS
        n_scored, n_unscored = int(scored.sum()), int((~scored).sum())
        if n_scored:
            ids = sorted(set(bundle.label_map) | set(classes.tolist()))
            names = [bundle.label_map.get(i, str(i)) for i in ids]
            cm = confusion_matrix(y_true[scored], y_pred[scored], labels=ids)
            pd.DataFrame(cm, index=[f"true_{n}" for n in names],
                         columns=[f"pred_{n}" for n in names]).to_csv(cm_path)
            log.info("Confusion matrix over %d labelled pixels (%d had no prediction): accuracy %.4f, "
                     "balanced accuracy %.4f",
                     n_scored, n_unscored, accuracy_score(y_true[scored], y_pred[scored]),
                     balanced_accuracy_score(y_true[scored], y_pred[scored]))
            if truth_split is None:
                log.warning("These labelled pixels may include the model's TRAINING pixels, so the matrix "
                            "can be optimistic. Use truth_split_file + truth_split='test' to score held-out "
                            "pixels only.")
        else:
            log.warning("No labelled pixel received a prediction; no confusion matrix written.")
            cm_path = None

    preview = None
    if make_preview:
        preview = _write_preview(img, class_path, out_dir / f"{stem}_prediction.png",
                                 bundle.label_map, colors, preview_max_size)

    named = {bundle.label_map.get(c, str(c)): n for c, n in counts.items()}
    log.info("Done. %d valid px, %d nodata px. Class counts: %s", n_valid, n_nodata, named)
    if table_path is not None:
        log.info("Pixel table: %d rows -> %s", n_rows, table_path)
    return PredictionResult(class_path, conf_path, preview, named, n_valid, n_nodata,
                            table_path, n_rows, stride, cm_path, n_scored, n_unscored)


def _write_preview(img: ImageSource, class_path: Path, png_path: Path,
                   label_map: Mapping[int, str], colors, max_size: int) -> Path:
    """Write a downsampled prediction preview and return its path."""
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    scale = min(1.0, max_size / max(img.width, img.height))
    h, w = max(1, int(img.height * scale)), max(1, int(img.width * scale))
    with rasterio.open(class_path) as ds:
        cls = ds.read(1, out_shape=(h, w), resampling=Resampling.nearest)

    rgba = np.zeros((h, w, 4), dtype=float)
    for i, rgb in colors.items():
        rgba[cls == i] = (*(np.array(rgb) / 255.0), 1.0)

    fig, axes = plt.subplots(1, 2, figsize=(14, 7))
    axes[0].imshow(img.read_rgb_preview(max_size))
    axes[0].set_title("Input image")
    axes[1].imshow(np.ones((h, w, 3)) * 0.1)             # dark backdrop so nodata is visible
    axes[1].imshow(rgba)
    axes[1].set_title("Predicted classes")
    for ax in axes:
        ax.set_xticks([]); ax.set_yticks([])
    handles = [Patch(color=np.array(colors[i]) / 255.0, label=label_map[i]) for i in sorted(label_map)]
    fig.legend(handles=handles, loc="lower center", ncol=len(handles), frameon=False)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(png_path, dpi=150)
    plt.close(fig)
    return png_path


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Classify a bare GeoTIFF with a trained model.")
    ap.add_argument("model", help="path to model.joblib")
    ap.add_argument("image", help="path to the GeoTIFF to classify")
    ap.add_argument("-o", "--output-dir", default="predictions")
    ap.add_argument("--bands", default=None,
                    help="band order, e.g. 'R=1,G=2,B=3,NIR=4' (default matches training)")
    ap.add_argument("--tile-size", type=int, default=1024)
    ap.add_argument("--no-confidence", action="store_true")
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--no-table", action="store_true", help="do not write the per-pixel CSV")
    ap.add_argument("--table-stride", type=int, default=None,
                    help="keep every k-th pixel in the CSV (default: automatic; 1 = every pixel)")
    ap.add_argument("--max-table-rows", type=int, default=5_000_000)
    ap.add_argument("--truth", default=None,
                    help="CSV of labelled points (image_id, pixel_id, coordinates, label) -> confusion matrix")
    ap.add_argument("--truth-image-id", default=None, help="only use truth rows with this image_id")
    ap.add_argument("--truth-split-file", default=None, help="predictions.csv from run_pipeline")
    ap.add_argument("--truth-split", default=None, choices=["train", "test"],
                    help="score only labelled pixels in this split (needs --truth-split-file)")
    ap.add_argument("--source-crs", default=None, help="CRS of the truth coordinates, e.g. EPSG:26914")
    ap.add_argument("--coord-system", default="auto")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    bm = ({k.strip(): int(v) for k, v in (p.split("=") for p in args.bands.split(","))}
          if args.bands else None)
    res = predict_image(args.model, args.image, args.output_dir, band_map=bm,
                        tile_size=args.tile_size, write_confidence=not args.no_confidence,
                        make_preview=not args.no_preview, write_pixel_table=not args.no_table,
                        table_stride=args.table_stride, max_table_rows=args.max_table_rows,
                        truth=args.truth, truth_image_id=args.truth_image_id,
                        truth_split_file=args.truth_split_file, truth_split=args.truth_split,
                        coord_system=args.coord_system, source_crs=args.source_crs)
    print(res)
