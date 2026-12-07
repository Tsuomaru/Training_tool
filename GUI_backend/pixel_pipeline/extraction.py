"""
extraction.py  -  STAGE 1: polygon and pixel data extraction
============================================================
    build_raw_dataframe()          (image_id, pixel_id, coordinates, label)
    densify_polygon()              optional, ownership still TBD with training team
    densify_polygons_to_records()  optional polygon -> dense point records
"""

from __future__ import annotations

import ast
from typing import Any, Iterable, Mapping, Sequence, TYPE_CHECKING

import numpy as np
import pandas as pd

from .common import (
    DEFAULT_LABEL_MAP,
    RAW_COLUMNS,
    EmptyDataError,
    PipelineError,
    SchemaError,
    encode_labels,
    log,
)

if TYPE_CHECKING:  # pragma: no cover
    from .preparation import ImageRegistry


def _parse_coordinate(value: Any) -> tuple[float, float] | None:
    """Return (a, b) floats or None when the value is not a finite coordinate pair."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return None
    try:
        a, b = value
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return None
    return (a, b) if np.isfinite(a) and np.isfinite(b) else None


def _is_missing_scalar(value: Any) -> bool:
    """True when `value` is null-like or blank for the row-validation rules."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    try:
        return bool(pd.isna(value))
    except TypeError:
        return False


def build_raw_dataframe(
    records: Iterable[Sequence[Any]] | Iterable[Mapping[str, Any]] | pd.DataFrame,
    *,
    label_map: Mapping[int, str] | None = None,
    require_label: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Build the raw point table: one row per point, polygon vertices stored as independent
    labelled points (polygon identity is intentionally not kept).

    `records` may be tuples (image_id, pixel_id, (a, b), label), dicts with those keys,
    or a DataFrame with those columns.  Set `require_label=False` for inference data.

    Returns (clean, rejects).  `rejects` has the original columns plus `reason`.
    Boundary cases handled: wrong shape, empty input, missing ids, malformed / NaN / inf
    coordinates, missing or unknown labels, duplicate (image_id, pixel_id), and identical
    locations carrying conflicting labels.
    """
    label_map = dict(label_map or DEFAULT_LABEL_MAP)

    # ---- shape / schema ------------------------------------------------------------
    if isinstance(records, pd.DataFrame):
        missing = [c for c in RAW_COLUMNS if c not in records.columns]
        if missing:
            raise SchemaError(f"DataFrame is missing required columns: {missing}")
        df = records[RAW_COLUMNS].copy()
    else:
        rows = list(records)
        if not rows:
            raise EmptyDataError("No records supplied.")
        try:
            if isinstance(rows[0], Mapping):
                df = pd.DataFrame(rows)[RAW_COLUMNS]
            else:
                df = pd.DataFrame(rows, columns=RAW_COLUMNS)
        except (KeyError, ValueError) as exc:
            raise SchemaError(
                f"Each record must be (image_id, pixel_id, coordinates, label): {exc}"
            ) from exc
    if df.empty:
        raise EmptyDataError("No records supplied.")
    df = df.reset_index(drop=True)

    # ---- row-level validation (first failing rule wins) ----------------------------
    reasons = pd.Series("", index=df.index, dtype=object)

    def flag(mask: pd.Series, reason: str) -> None:
        """Mark the first unassigned validation failure for matching rows."""
        reasons[mask & (reasons == "")] = reason

    parsed = df["coordinates"].map(_parse_coordinate)
    encoded = encode_labels(df["label"], label_map)

    missing_ids = df["image_id"].map(_is_missing_scalar) | df["pixel_id"].map(_is_missing_scalar)
    flag(missing_ids, "missing_image_or_pixel_id")
    flag(parsed.map(lambda p: p is None), "invalid_coordinates")
    if require_label:
        flag(df["label"].map(_is_missing_scalar), "missing_label")
    flag(df["label"].map(lambda v: not _is_missing_scalar(v)) & encoded.isna(), "unknown_label")
    flag(df.duplicated(["image_id", "pixel_id"], keep="first"), "duplicate_pixel_id")

    ok = reasons == ""
    if ok.any():
        sub = pd.DataFrame({
            "image_id": df.loc[ok, "image_id"],
            "cx": parsed[ok].map(lambda p: p[0]),
            "cy": parsed[ok].map(lambda p: p[1]),
            "lab": encoded[ok],
        })
        n_labels = sub.groupby(["image_id", "cx", "cy"])["lab"].transform("nunique")
        conflict = pd.Series(False, index=df.index)
        conflict[sub.index] = n_labels > 1
        flag(conflict, "conflicting_labels_at_same_location")

    ok = reasons == ""
    rejects = df.loc[~ok].assign(reason=reasons[~ok])
    if len(rejects):
        log.warning("Stage 1 rejected %d/%d rows: %s", len(rejects), len(df),
                    rejects["reason"].value_counts().to_dict())

    clean = df.loc[ok].copy()
    clean["coordinates"] = parsed[ok]
    clean = clean.reset_index(drop=True)
    if clean.empty:
        err = EmptyDataError("Every input row was rejected; see `.rejects` for reasons.")
        err.rejects = rejects
        raise err
    return clean, rejects.reset_index(drop=True)


# ---- Optional polygon densification -------------------------------------------------
# OPEN QUESTION for the training team: who densifies?  Both options are supported:
#   (a) upstream/training team densifies and sends us dense points  -> not needed here
#   (b) we densify at ingestion with the helpers below, then feed rows to build_raw_dataframe()
def _points_in_polygon(px: np.ndarray, py: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Vectorised even-odd ray casting."""
    inside = np.zeros(px.shape, dtype=bool)
    x1, y1 = poly[:, 0], poly[:, 1]
    x2, y2 = np.roll(x1, -1), np.roll(y1, -1)
    for ax, ay, bx, by in zip(x1, y1, x2, y2):
        crosses = (ay > py) != (by > py)
        with np.errstate(divide="ignore", invalid="ignore"):
            x_int = (bx - ax) * (py - ay) / (by - ay) + ax
        inside ^= crosses & (px < x_int)
    return inside


def densify_polygon(vertices_px: np.ndarray, shape: tuple[int, int] | None = None) -> np.ndarray:
    """
    All pixels whose centre lies inside the polygon.
    `vertices_px`: (N, 2) float array in pixel space (x=col, y=row).
    `shape`: optional (height, width) used to clip to the image.
    Returns an (M, 2) int array of (x, y). Degenerate polygons (<3 vertices) fall back to
    the pixels containing their vertices.
    """
    v = np.asarray(vertices_px, dtype=float)
    if v.ndim != 2 or v.shape[1] != 2 or len(v) == 0 or not np.isfinite(v).all():
        raise ValueError("vertices_px must be a finite (N, 2) array with N >= 1")
    if len(v) >= 2 and np.allclose(v[0], v[-1]):
        v = v[:-1]  # drop closing vertex

    def clip(pts: np.ndarray) -> np.ndarray:
        """Remove polygon vertices outside the raster pixel bounds."""
        if shape is None or len(pts) == 0:
            return pts
        h, w = shape
        return pts[(pts[:, 0] >= 0) & (pts[:, 0] < w) & (pts[:, 1] >= 0) & (pts[:, 1] < h)]

    vertex_pixels = np.unique(np.floor(v).astype(np.int64), axis=0)
    if len(v) < 3:
        return clip(vertex_pixels)

    x0, y0 = np.floor(v.min(axis=0)).astype(int)
    x1, y1 = np.ceil(v.max(axis=0)).astype(int)
    if shape is not None:
        h, w = shape
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, w), min(y1, h)
    if x1 <= x0 or y1 <= y0:
        return np.empty((0, 2), dtype=np.int64)

    gx, gy = np.meshgrid(np.arange(x0, x1), np.arange(y0, y1))
    gx, gy = gx.ravel(), gy.ravel()
    inside = _points_in_polygon(gx + 0.5, gy + 0.5, v)
    out = np.column_stack([gx[inside], gy[inside]]).astype(np.int64)
    return out if len(out) else clip(vertex_pixels)   # sliver polygons: keep vertex pixels


def densify_polygons_to_records(
    polygons: Iterable[tuple[Any, Sequence[tuple[float, float]], Any]],
    images: "ImageRegistry",
    *,
    coord_system: str = "auto",
    source_crs: Any = None,
) -> list[tuple[Any, str, tuple[float, float], Any]]:
    """
    polygons: iterable of (image_id, [(a, b), ...vertices], label).
    Returns raw records (image_id, pixel_id, (easting, northing), label) for every pixel inside
    each polygon, with coordinates expressed in the image's own CRS, ready for
    build_raw_dataframe().  Polygons that cannot be processed are logged and skipped.
    """
    from .preparation import coords_to_pixel_float  # local import: stage 2 helper

    out: list[tuple[Any, str, tuple[float, float], Any]] = []
    for k, (image_id, verts, label) in enumerate(polygons):
        try:
            img = images.get(image_id)
            cols, rows, _ = coords_to_pixel_float(np.asarray(verts, float), img,
                                                   coord_system=coord_system, source_crs=source_crs)
            px = densify_polygon(np.column_stack([cols, rows]), shape=(img.height, img.width))
        except (PipelineError, ValueError) as exc:
            log.warning("Skipping polygon %d (%s): %s", k, image_id, exc)
            continue
        t = img.transform
        xs, ys = px[:, 0] + 0.5, px[:, 1] + 0.5
        east, north = t.a * xs + t.b * ys + t.c, t.d * xs + t.e * ys + t.f
        out.extend((image_id, f"poly{k}_{i}", (float(e), float(n)), label)
                   for i, (e, n) in enumerate(zip(east, north)))
    return out
