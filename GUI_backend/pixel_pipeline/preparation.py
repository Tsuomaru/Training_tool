"""
preparation.py  -  STAGE 2: data preparation
============================================
    ImageSource / ImageRegistry    GeoTIFF access
    detect_coordinate_system()     UTM / projected vs. lat-lon detection
    coords_to_pixels()             coordinates -> (x, y) pixel values
    build_feature_dataframe()      (image_id, pixel_id, xy, R, G, B, grayscale, NDVI, NIR, label)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import numpy as np
import pandas as pd

try:
    import rasterio
    from rasterio.crs import CRS
    from rasterio.enums import Resampling
    from rasterio.windows import Window
    from pyproj import Transformer
except ImportError as exc:  # pragma: no cover
    raise ImportError("pixel_pipeline needs rasterio and pyproj:  pip install rasterio pyproj") from exc

from .common import (
    BAND_NAMES,
    DEFAULT_BAND_MAP,
    DEFAULT_LABEL_MAP,
    FEATURE_TABLE_COLUMNS,
    RAW_COLUMNS,
    CoordinateSystemError,
    EmptyDataError,
    ImageAccessError,
    encode_labels,
    log,
)


class ImageSource:
    """Lightweight handle on one GeoTIFF: metadata is cached, pixels are read on demand."""

    def __init__(self, path: str | Path, band_map: Mapping[str, int] | None = None,
                 nodata: float | None = None):
        """Open raster metadata and configure lazy pixel access."""
        self.path = Path(path)
        if not self.path.exists():
            raise ImageAccessError(f"Image not found: {self.path}")
        self.band_map = dict(band_map or DEFAULT_BAND_MAP)
        try:
            with rasterio.open(self.path) as ds:
                self.width, self.height, self.count = ds.width, ds.height, ds.count
                self.transform, self.crs, self.bounds = ds.transform, ds.crs, ds.bounds
                self.nodata = nodata if nodata is not None else ds.nodata
        except rasterio.errors.RasterioIOError as exc:
            raise ImageAccessError(f"Cannot open {self.path}: {exc}") from exc
        bad = {k: v for k, v in self.band_map.items() if not 1 <= v <= self.count}
        if bad:
            raise ImageAccessError(f"{self.path.name} has {self.count} bands; invalid band_map entries {bad}")
        if not all(b in self.band_map for b in ("R", "G", "B")):
            raise ImageAccessError("band_map must at least define R, G and B")
        self.georeferenced = self.crs is not None

    def read_pixels(self, xs: np.ndarray, ys: np.ndarray):
        """Sample R, G, B, NIR at integer pixel coordinates.
        Returns (values: dict[name -> float array], in_bounds, is_nodata).
        A missing NIR band yields NaN.  Reads only the bounding window of the requested points."""
        xs, ys = np.asarray(xs, dtype=np.int64), np.asarray(ys, dtype=np.int64)
        n = len(xs)
        values = {b: np.full(n, np.nan) for b in BAND_NAMES}
        in_bounds = (xs >= 0) & (xs < self.width) & (ys >= 0) & (ys < self.height)
        is_nodata = np.zeros(n, dtype=bool)
        if not in_bounds.any():
            return values, in_bounds, is_nodata

        present = [b for b in BAND_NAMES if b in self.band_map]
        x0, x1 = xs[in_bounds].min(), xs[in_bounds].max() + 1
        y0, y1 = ys[in_bounds].min(), ys[in_bounds].max() + 1
        with rasterio.open(self.path) as ds:
            data = ds.read([self.band_map[b] for b in present],
                           window=Window(x0, y0, x1 - x0, y1 - y0)).astype("float64")
        for k, b in enumerate(present):
            values[b][in_bounds] = data[k, ys[in_bounds] - y0, xs[in_bounds] - x0]

        stack = np.vstack([values[b] for b in present])
        is_nodata = in_bounds & np.isnan(stack).any(axis=0)
        if self.nodata is not None and not np.isnan(self.nodata):
            is_nodata |= in_bounds & (stack == self.nodata).all(axis=0)
        return values, in_bounds, is_nodata

    def read_rgb_preview(self, max_size: int = 1500) -> np.ndarray:
        """Down-sampled, contrast-stretched RGB array (H, W, 3) in [0, 1] for plotting."""
        scale = min(1.0, max_size / max(self.width, self.height))
        h, w = max(1, int(self.height * scale)), max(1, int(self.width * scale))
        idx = [self.band_map[b] for b in ("R", "G", "B")]
        with rasterio.open(self.path) as ds:
            data = ds.read(idx, out_shape=(3, h, w), resampling=Resampling.average).astype(float)
        rgb = np.moveaxis(data, 0, -1)
        lo, hi = np.nanpercentile(rgb, 2, axis=(0, 1)), np.nanpercentile(rgb, 98, axis=(0, 1))
        return np.clip((rgb - lo) / np.where(hi > lo, hi - lo, 1), 0, 1)


class ImageRegistry:
    """image_id -> ImageSource, opened lazily and cached. Accepts paths or ImageSource objects."""

    def __init__(self, images: Mapping[Any, str | Path | ImageSource],
                 band_map: Mapping[str, int] | None = None):
        """Initialize lazy raster handles for the supplied image mapping."""
        self._spec, self._band_map, self._cache = dict(images), band_map, {}

    def get(self, image_id: Any) -> ImageSource:
        """Return a cached raster handle, creating it on first access."""
        if image_id in self._cache:
            return self._cache[image_id]
        spec = self._spec.get(image_id, self._spec.get(str(image_id)))
        if spec is None:
            raise ImageAccessError(f"No image registered for image_id={image_id!r}")
        src = spec if isinstance(spec, ImageSource) else ImageSource(spec, self._band_map)
        self._cache[image_id] = src
        return src


# ---- coordinate system detection & conversion --------------------------------------
_SYSTEM_ALIASES = {"auto": "auto", "utm": "projected", "projected": "projected",
                   "latlon": "geographic", "lonlat": "geographic", "geographic": "geographic",
                   "wgs84": "geographic", "pixel": "pixel"}


def _fraction_inside(x: np.ndarray, y: np.ndarray, bounds) -> float:
    """Return the fraction of finite coordinates inside raster bounds."""
    ok = (np.isfinite(x) & np.isfinite(y) & (x >= bounds.left) & (x <= bounds.right)
          & (y >= bounds.bottom) & (y <= bounds.top))
    return float(ok.mean()) if len(ok) else 0.0


def detect_coordinate_system(coords: np.ndarray, *, raster_crs=None, raster_bounds=None) -> str:
    """
    Decide whether (a, b) pairs are 'projected' (UTM etc., same CRS as the image) or 'geographic'
    (lon/lat, EPSG:4326).

    1. Magnitude heuristic: |a| <= 180 and |b| <= 90 looks like lon/lat, otherwise projected/UTM.
    2. If the image's CRS and bounds are known, the interpretation whose points actually land
       inside the image wins; this resolves small-valued projected CRSs and catches mismatches.
    """
    c = np.asarray(coords, dtype=float).reshape(-1, 2)
    if len(c) == 0:
        raise CoordinateSystemError("No coordinates to classify.")
    looks_geo = bool(np.nanmax(np.abs(c[:, 0])) <= 180 and np.nanmax(np.abs(c[:, 1])) <= 90)
    heuristic = "geographic" if looks_geo else "projected"
    if raster_crs is None or raster_bounds is None or raster_crs.is_geographic:
        return heuristic

    native = _fraction_inside(c[:, 0], c[:, 1], raster_bounds)
    geo = 0.0
    if looks_geo:
        tr = Transformer.from_crs(CRS.from_epsg(4326), raster_crs, always_xy=True)
        gx, gy = tr.transform(c[:, 0], c[:, 1])
        geo = _fraction_inside(np.asarray(gx), np.asarray(gy), raster_bounds)
    if native == 0.0 and geo == 0.0:
        log.warning("Coordinates fall outside the image under both interpretations; "
                    "using magnitude heuristic (%s).", heuristic)
        return heuristic
    return "geographic" if geo > native else "projected" if native > geo else heuristic


def coords_to_pixel_float(coords: np.ndarray, image: ImageSource, *, coord_system: str = "auto",
                          source_crs: Any = None) -> tuple[np.ndarray, np.ndarray, str]:
    """
    Convert (a, b) coordinates to continuous pixel positions (cols, rows) in `image`.
    coord_system: 'auto' (detect) | 'utm'/'projected' | 'latlon'/'geographic' | 'pixel'.
    `source_crs` (e.g. 'EPSG:32614') overrides detection entirely.
    Returns (cols, rows, system_used).
    """
    c = np.asarray(coords, dtype=float).reshape(-1, 2)
    try:
        system = _SYSTEM_ALIASES[coord_system.lower()]
    except KeyError:
        raise CoordinateSystemError(f"Unknown coord_system {coord_system!r}; use {sorted(_SYSTEM_ALIASES)}")
    if system == "pixel":
        return c[:, 0], c[:, 1], "pixel"
    if not image.georeferenced:
        raise CoordinateSystemError(f"{image.path.name} has no CRS; use coord_system='pixel'.")

    if source_crs is not None:
        src = CRS.from_user_input(source_crs)
        system = "geographic" if src.is_geographic else "projected"
    else:
        if system == "auto":
            system = detect_coordinate_system(c, raster_crs=image.crs, raster_bounds=image.bounds)
        src = CRS.from_epsg(4326) if system == "geographic" else image.crs

    x, y = c[:, 0], c[:, 1]
    if src != image.crs:
        x, y = Transformer.from_crs(src, image.crs, always_xy=True).transform(x, y)
        x, y = np.asarray(x), np.asarray(y)
    inv = ~image.transform
    return inv.a * x + inv.b * y + inv.c, inv.d * x + inv.e * y + inv.f, system


def coords_to_pixels(coords: np.ndarray, image: ImageSource, *, coord_system: str = "auto",
                     source_crs: Any = None) -> tuple[np.ndarray, np.ndarray, str]:
    """Like coords_to_pixel_float but returns integer (x, y) = (col, row).
    Untransformable points become (-1, -1) so they are caught by the bounds check."""
    cols, rows, system = coords_to_pixel_float(coords, image, coord_system=coord_system,
                                               source_crs=source_crs)
    finite = np.isfinite(cols) & np.isfinite(rows)
    xi = np.where(finite, np.floor(np.where(finite, cols, 0)), -1).astype(np.int64)
    yi = np.where(finite, np.floor(np.where(finite, rows, 0)), -1).astype(np.int64)
    return xi, yi, system


def build_feature_dataframe(
    raw_df: pd.DataFrame,
    images: ImageRegistry | Mapping[Any, str | Path | ImageSource],
    *,
    coord_system: str = "auto",
    source_crs: Any = None,
    label_map: Mapping[int, str] | None = None,
    band_map: Mapping[str, int] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    raw_df  ->  (image_id, pixel_id, xy, x, y, R, G, B, grayscale, NDVI, NIR, label)

    The label column is numeric (see `label_map`, e.g. 1=grass, 2=tree, 3=roof).
    Returns (features, rejects).  Rejection reasons: image_unavailable, coordinate_error,
    out_of_bounds, nodata_pixel, duplicate_pixel, conflicting_labels_same_pixel.
    """
    label_map = dict(label_map or DEFAULT_LABEL_MAP)
    registry = images if isinstance(images, ImageRegistry) else ImageRegistry(images, band_map)

    parts: list[pd.DataFrame] = []
    rejected: list[pd.DataFrame] = []

    def reject(idx, reason: str) -> None:
        """Collect rejected rows with a validation reason."""
        if len(idx):
            rejected.append(raw_df.loc[idx].assign(reason=reason))

    for image_id, grp in raw_df.groupby("image_id", sort=False):
        try:
            img = registry.get(image_id)
            coords = np.array(grp["coordinates"].tolist(), dtype=float)
            xi, yi, system = coords_to_pixels(coords, img, coord_system=coord_system,
                                              source_crs=source_crs)
        except ImageAccessError as exc:
            log.error("image %r unavailable: %s", image_id, exc)
            reject(grp.index, f"image_unavailable: {exc}")
            continue
        except (CoordinateSystemError, ValueError) as exc:
            log.error("image %r coordinate error: %s", image_id, exc)
            reject(grp.index, f"coordinate_error: {exc}")
            continue
        log.info("image %r: %d points, coordinate system = %s", image_id, len(grp), system)

        vals, in_bounds, is_nodata = img.read_pixels(xi, yi)
        reject(grp.index[~in_bounds], "out_of_bounds")
        reject(grp.index[in_bounds & is_nodata], "nodata_pixel")
        keep = in_bounds & ~is_nodata
        if not keep.any():
            continue

        R, G, B, NIR = (vals[b][keep] for b in BAND_NAMES)
        with np.errstate(divide="ignore", invalid="ignore"):
            denom = NIR + R
            ndvi = (NIR - R) / denom
        ndvi[denom == 0] = 0.0                      # NaN stays NaN when there is no NIR band
        g = grp[keep]
        parts.append(pd.DataFrame({
            "image_id": g["image_id"].to_numpy(), "pixel_id": g["pixel_id"].to_numpy(),
            "xy": list(zip(xi[keep].tolist(), yi[keep].tolist())),
            "x": xi[keep], "y": yi[keep],
            "R": R, "G": G, "B": B, "grayscale": 0.299 * R + 0.587 * G + 0.114 * B,
            "NDVI": ndvi, "NIR": NIR,
            "label": encode_labels(g["label"], label_map).to_numpy(),
            "_src": g.index.to_numpy(),
        }))

    rejects = (pd.concat(rejected, ignore_index=True) if rejected
               else pd.DataFrame(columns=RAW_COLUMNS + ["reason"]))
    if not parts:
        err = EmptyDataError("No valid pixels could be extracted from any image.")
        err.rejects = rejects
        raise err
    feats = pd.concat(parts, ignore_index=True)

    # Distinct points can land on the same pixel (dense polygons, GSD coarser than the labels).
    dup = feats.duplicated(["image_id", "x", "y", "label"], keep="first")
    conflict = feats.groupby(["image_id", "x", "y"])["label"].transform("nunique") > 1
    extra = []
    for mask, reason in ((dup & ~conflict, "duplicate_pixel"),
                         (conflict, "conflicting_labels_same_pixel")):
        if mask.any():
            extra.append(raw_df.loc[feats.loc[mask, "_src"]].assign(reason=reason))
    if extra:
        rejects = pd.concat([rejects, *extra], ignore_index=True)
    feats = feats.loc[~(dup | conflict)].drop(columns="_src").reset_index(drop=True)
    feats["label"] = feats["label"].astype("Int64")

    if len(rejects):
        log.warning("Stage 2 rejected %d rows: %s", len(rejects),
                    rejects["reason"].str.split(":").str[0].value_counts().to_dict())
    if feats.empty:
        err = EmptyDataError("All points were rejected during feature extraction.")
        err.rejects = rejects
        raise err
    return feats[FEATURE_TABLE_COLUMNS], rejects


# ======================================================================================
# Whole-image (bare image) feature extraction  -  used to build prediction maps
# ======================================================================================
def derive_features(R: np.ndarray, G: np.ndarray, B: np.ndarray, NIR: np.ndarray) -> dict[str, np.ndarray]:
    """All model features from band arrays of any shape. NDVI is NaN where NIR is NaN."""
    with np.errstate(divide="ignore", invalid="ignore"):
        denom = NIR + R
        ndvi = (NIR - R) / denom
    ndvi = np.where(denom == 0, 0.0, ndvi)
    return {"R": R, "G": G, "B": B, "NIR": NIR,
            "grayscale": 0.299 * R + 0.587 * G + 0.114 * B, "NDVI": ndvi}


def iter_windows(image: ImageSource, block_size: int = 512):
    """Yield rasterio Windows that tile the whole image (edge tiles are smaller)."""
    for y0 in range(0, image.height, block_size):
        for x0 in range(0, image.width, block_size):
            yield Window(x0, y0, min(block_size, image.width - x0), min(block_size, image.height - y0))


def read_block_features(image: ImageSource, window: Window) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """
    Features for EVERY pixel in `window`, computed exactly as build_feature_dataframe does.
    Returns (features: dict[name -> (h, w) float array], valid: (h, w) bool array).
    `valid` is False for nodata / NaN pixels. A missing NIR band yields NaN NIR and NDVI.
    """
    present = [b for b in BAND_NAMES if b in image.band_map]
    with rasterio.open(image.path) as ds:
        data = ds.read([image.band_map[b] for b in present], window=window).astype("float64")
    h, w = data.shape[1:]
    bands = {b: np.full((h, w), np.nan) for b in BAND_NAMES}
    for k, b in enumerate(present):
        bands[b] = data[k]
    valid = ~np.isnan(data).any(axis=0)
    if image.nodata is not None and not np.isnan(image.nodata):
        valid &= ~(data == image.nodata).all(axis=0)
    return derive_features(bands["R"], bands["G"], bands["B"], bands["NIR"]), valid
