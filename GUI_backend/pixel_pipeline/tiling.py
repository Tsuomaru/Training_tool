"""
tiling.py  -  split big GeoTIFFs into tiles and route labelled points to them
=============================================================================
Why: build_feature_dataframe reads the bounding rectangle of ALL points of an image in one go.
For a huge image with points spread out, that rectangle can be several GB. Cutting the image
into tiles and treating every tile as its own "image" keeps memory small, and also lets the
train/test split hold out whole tiles (a stricter, less optimistic test).

Two layers
----------
1. tile_raster / iter_tiles / iter_windows / tile_for_pixel
       the generic tiling helpers (windowed reads; the full image is never loaded)
2. prepare_tiled_inputs()
       glue for the pipeline: takes the usual records + {image_id: big_image_path}, writes ONLY the
       tiles that contain at least one point, and returns records re-labelled so that
       image_id = tile_id, plus the matching {tile_id: tile_path} dict for run_pipeline.

Typical use (see run_pipeline_tiled in main.py, which does all of this for you):

    tiled = prepare_tiled_inputs(df, {"img_302d04704c": "big.tif"}, "tiles/",
                                 tile_size=2048, source_crs="EPSG:26914")
    result = run_pipeline(tiled.records, tiled.images, label_map=..., source_crs="EPSG:26914")

Notes
-----
* Tiles keep the original CRS and get the right affine transform, so the point coordinates do not
  change at all: only image_id is replaced by the id of the tile containing the point.
* Use overlap=0 for training. With overlap, a point is assigned to the FIRST tile that contains
  it, so no point is ever duplicated, but the overlap then buys you nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

import numpy as np
import pandas as pd
import rasterio
from rasterio.windows import Window, bounds as window_bounds, transform as window_transform

from .common import (
    RAW_COLUMNS,
    CoordinateSystemError,
    EmptyDataError,
    ImageAccessError,
    SchemaError,
    log,
)
from .extraction import _parse_coordinate
from .preparation import ImageRegistry, ImageSource, coords_to_pixels


# ======================================================================================
# 1. Generic tiling helpers
# ======================================================================================
def iter_windows(width: int, height: int, tile_size: int | tuple[int, int] = 1024,
                 overlap: int = 0, edge: str = "keep") -> Iterator[Window]:
    """
    Yield row-major windows covering a width x height raster.

    tile_size : int or (tile_height, tile_width)
    overlap   : pixels shared between neighbouring tiles (stride = tile_size - overlap)
    edge      : what to do with partial tiles on the right/bottom edge
        'keep' - emit them smaller than tile_size  (default; no invented pixels)
        'drop' - discard them
        'pad'  - emit full-size windows that extend past the image; tile_raster() fills the
                 outside with nodata/0 (all tiles end up identical in shape)
    """
    th, tw = (tile_size, tile_size) if isinstance(tile_size, int) else tile_size
    if th <= 0 or tw <= 0:
        raise ValueError("tile_size must be positive")
    if not (0 <= overlap < min(th, tw)):
        raise ValueError("overlap must satisfy 0 <= overlap < tile_size")
    if edge not in {"keep", "drop", "pad"}:
        raise ValueError("edge must be 'keep', 'drop' or 'pad'")

    sy, sx = th - overlap, tw - overlap
    for row in range(0, height, sy):
        for col in range(0, width, sx):
            # A tile that starts inside the previous tile's overlap-only strip adds nothing new.
            if (row > 0 and row + overlap >= height) or (col > 0 and col + overlap >= width):
                continue
            h, w = min(th, height - row), min(tw, width - col)
            partial = h < th or w < tw
            if partial and edge == "drop":
                continue
            yield Window(col, row, tw, th) if (partial and edge == "pad") else Window(col, row, w, h)


@dataclass
class Tile:
    tile_id: str
    window: Window
    transform: rasterio.Affine
    data: np.ndarray            # (bands, h, w)
    valid_fraction: float       # share of pixels that are not nodata / outside the image


def _tile_id(stem: str, window: Window) -> str:
    """Create a stable tile identifier from its raster offsets."""
    return f"{stem}_r{int(window.row_off):06d}_c{int(window.col_off):06d}"


def _read_tile(src: rasterio.DatasetReader, window: Window, edge: str):
    """Read a tile and optionally pad edge data to a uniform shape."""
    pad = edge == "pad"
    fill = src.nodata if src.nodata is not None else 0
    data = src.read(window=window, boundless=pad, fill_value=fill if pad else None)
    mask = src.dataset_mask(window=window, boundless=pad)      # 0 = invalid, 255 = valid
    return data, float((mask > 0).mean())


def iter_tiles(src_path: str | Path, tile_size: int | tuple[int, int] = 1024, overlap: int = 0,
               edge: str = "keep", min_valid_fraction: float = 0.0) -> Iterator[Tile]:
    """Stream tiles one at a time. Tiles with valid_fraction < min_valid_fraction (or entirely
    empty when min_valid_fraction == 0) are skipped."""
    src_path = Path(src_path)
    with rasterio.open(src_path) as src:
        for win in iter_windows(src.width, src.height, tile_size, overlap, edge):
            data, valid = _read_tile(src, win, edge)
            if valid == 0 or valid < min_valid_fraction:
                continue
            yield Tile(_tile_id(src_path.stem, win), win, window_transform(win, src.transform),
                       data, valid)


def tile_raster(
    src_path: str | Path,
    out_dir: str | Path,
    tile_size: int | tuple[int, int] = 1024,
    overlap: int = 0,
    edge: str = "keep",
    min_valid_fraction: float = 0.01,
    compress: str | None = "deflate",
    overwrite: bool = False,
    windows: Iterable[Window] | None = None,
) -> pd.DataFrame:
    """
    Write GeoTIFF tiles to `out_dir` and return (and save as tile_index.csv) an index with:
    tile_id, path, col_off, row_off, width, height, valid_fraction, minx, miny, maxx, maxy, crs.

    min_valid_fraction : skip tiles whose share of valid (non-nodata) pixels is below this.
                         If the file has no nodata value everything counts as valid, so only
                         tiles outside the image are removed.
    overwrite          : False -> existing tile files are kept (cheap resume after interruption).
    windows            : write ONLY these windows instead of the full grid (used by
                         prepare_tiled_inputs to skip tiles that contain no labelled points).
    """
    src_path, out_dir = Path(src_path), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    n_skipped = 0

    with rasterio.open(src_path) as src:
        log.info("%s: %d x %d px, %d bands, %s, internal block %s, %.2f GB",
                 src_path.name, src.width, src.height, src.count, src.dtypes[0],
                 src.block_shapes[0], src_path.stat().st_size / 1e9)
        if windows is None:
            windows = list(iter_windows(src.width, src.height, tile_size, overlap, edge))
        else:
            windows = list(windows)
        log.info("%d tiles to write (tile_size=%s, overlap=%d, edge=%s)",
                 len(windows), tile_size, overlap, edge)

        profile = src.profile.copy()
        profile.update(driver="GTiff", BIGTIFF="IF_SAFER")
        if compress:
            profile.update(compress=compress)

        for k, win in enumerate(windows, 1):
            tid = _tile_id(src_path.stem, win)
            path = out_dir / f"{tid}.tif"
            data, valid = _read_tile(src, win, edge)
            if valid == 0 or valid < min_valid_fraction:
                n_skipped += 1
                continue

            t = window_transform(win, src.transform)
            if overwrite or not path.exists():
                h, w = data.shape[1:]
                prof = dict(profile, height=h, width=w, transform=t)
                prof.pop("blockxsize", None), prof.pop("blockysize", None), prof.pop("tiled", None)
                if min(h, w) >= 256:
                    prof.update(tiled=True, blockxsize=256, blockysize=256)
                with rasterio.open(path, "w", **prof) as dst:
                    dst.write(data)

            minx, miny, maxx, maxy = window_bounds(win, src.transform)
            rows.append(dict(tile_id=tid, path=str(path), col_off=int(win.col_off),
                             row_off=int(win.row_off), width=int(data.shape[2]),
                             height=int(data.shape[1]), valid_fraction=round(valid, 4),
                             minx=minx, miny=miny, maxx=maxx, maxy=maxy,
                             crs=src.crs.to_string() if src.crs else None))
            if k % 50 == 0 or k == len(windows):
                log.info("  %d / %d windows processed", k, len(windows))

    index = pd.DataFrame(rows)
    index.to_csv(out_dir / "tile_index.csv", index=False)
    log.info("Wrote %d tiles (%d skipped as empty) to %s", len(index), n_skipped, out_dir)
    return index


def tile_for_pixel(index: pd.DataFrame, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """
    For full-image pixel positions (x=col, y=row) return the tile_id of the tile containing each
    (None when no tile covers it). With overlap, the first matching tile in the index wins.
    """
    x, y = np.asarray(x), np.asarray(y)
    out = np.full(len(x), None, dtype=object)
    for r in index.itertuples():
        m = (out == None) & (x >= r.col_off) & (x < r.col_off + r.width) \
            & (y >= r.row_off) & (y < r.row_off + r.height)       # noqa: E711
        out[m] = r.tile_id
    return out


# ======================================================================================
# 2. Pipeline glue: route labelled points to tiles
# ======================================================================================
def assign_points_to_windows(xi: np.ndarray, yi: np.ndarray, windows: list[Window]) -> np.ndarray:
    """
    For integer full-image pixel positions (xi=col, yi=row) return, per point, the position in
    `windows` of the first window containing it, or -1 when none does.
    """
    xi, yi = np.asarray(xi), np.asarray(yi)
    out = np.full(len(xi), -1, dtype=np.int64)
    todo = np.flatnonzero((xi >= 0) & (yi >= 0))
    for k, w in enumerate(windows):
        if todo.size == 0:
            break
        c0, r0 = int(w.col_off), int(w.row_off)
        hit = ((xi[todo] >= c0) & (xi[todo] < c0 + int(w.width))
               & (yi[todo] >= r0) & (yi[todo] < r0 + int(w.height)))
        out[todo[hit]] = k
        todo = todo[~hit]
    return out


@dataclass
class TiledInputs:
    """Ready-to-use inputs for run_pipeline, where every tile is treated as its own image."""
    records: pd.DataFrame          # image_id, pixel_id, coordinates, label  (image_id = tile_id)
    images: dict[str, str]         # tile_id -> tile GeoTIFF path
    tile_index: pd.DataFrame       # one row per written tile (+ source_image_id, n_points)
    rejects: pd.DataFrame          # points that could not be assigned to a tile, with `reason`


def _as_records_frame(records: Any) -> pd.DataFrame:
    """Normalize supplied records or a DataFrame to the pipeline input schema."""
    if isinstance(records, pd.DataFrame):
        missing = [c for c in RAW_COLUMNS if c not in records.columns]
        if missing:
            raise SchemaError(f"DataFrame is missing required columns: {missing}")
        return records[RAW_COLUMNS].copy().reset_index(drop=True)
    rows = list(records)
    if not rows:
        raise EmptyDataError("No records supplied.")
    try:
        if isinstance(rows[0], Mapping):
            return pd.DataFrame(rows)[RAW_COLUMNS].reset_index(drop=True)
        return pd.DataFrame(rows, columns=RAW_COLUMNS)
    except (KeyError, ValueError) as exc:
        raise SchemaError(f"Each record must be (image_id, pixel_id, coordinates, label): {exc}") from exc


def prepare_tiled_inputs(
    records: Any,
    images: Mapping[Any, str | Path | ImageSource],
    tile_dir: str | Path = "tiles",
    *,
    tile_size: int = 2048,
    overlap: int = 0,
    coord_system: str = "auto",
    source_crs: Any = None,
    band_map: Mapping[str, int] | None = None,
    overwrite: bool = False,
) -> TiledInputs:
    """
    Cut each big image into tiles, but ONLY write the tiles that contain labelled points, and
    return the records re-labelled so image_id = tile_id.

    records : same shapes as run_pipeline (DataFrame, tuples or dicts of image_id, pixel_id,
              coordinates, label). Labels are passed through untouched; label checking still
              happens later in the pipeline.
    images  : {image_id: path of the BIG image} (ImageSource objects are accepted too).

    Points that cannot be placed get a row in `rejects` instead of crashing the run. Reasons:
    invalid_coordinates, image_unavailable, coordinate_error, outside_image, tile_empty.
    """
    df = _as_records_frame(records)
    if df.empty:
        raise EmptyDataError("No records supplied.")
    tile_dir = Path(tile_dir)
    registry = ImageRegistry(images, band_map)

    parsed = df["coordinates"].map(_parse_coordinate)
    new_id = pd.Series([None] * len(df), index=df.index, dtype=object)
    rejected: list[pd.DataFrame] = []
    index_parts: list[pd.DataFrame] = []

    def reject(idx, reason: str) -> None:
        """Record rows that cannot be assigned to a tile."""
        if len(idx):
            rejected.append(df.loc[idx].assign(reason=reason))

    reject(df.index[parsed.isna()], "invalid_coordinates")

    for image_id, grp in df[parsed.notna()].groupby("image_id", sort=False):
        try:
            img = registry.get(image_id)
            coords = np.array(parsed.loc[grp.index].tolist(), dtype=float)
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

        wins = list(iter_windows(img.width, img.height, tile_size, overlap, "keep"))
        which = assign_points_to_windows(xi, yi, wins)
        reject(grp.index[which < 0], "outside_image")

        used = np.unique(which[which >= 0])
        if used.size == 0:
            continue
        log.info("image %r: %d points fall in %d of %d tiles (tile_size=%d, coordinate system = %s)",
                 image_id, int((which >= 0).sum()), used.size, len(wins), tile_size, system)

        safe = re.sub(r"[^\w.-]+", "_", str(image_id))
        index = tile_raster(img.path, tile_dir / safe, tile_size, overlap, "keep",
                            min_valid_fraction=0.0, overwrite=overwrite,
                            windows=[wins[k] for k in used])
        stem = img.path.stem
        written = set(index["tile_id"]) if len(index) else set()
        tid_of = {k: _tile_id(stem, wins[k]) for k in used}

        ok = np.array([which[i] >= 0 and tid_of[which[i]] in written for i in range(len(which))])
        empty = (which >= 0) & ~ok
        reject(grp.index[empty], "tile_empty")
        new_id.loc[grp.index[ok]] = [tid_of[k] for k in which[ok]]

        if len(index):
            index = index.assign(source_image_id=image_id)
            index_parts.append(index)

    kept = new_id.notna()
    rejects = (pd.concat(rejected, ignore_index=True) if rejected
               else pd.DataFrame(columns=RAW_COLUMNS + ["reason"]))
    if len(rejects):
        log.warning("Tiling rejected %d/%d points: %s", len(rejects), len(df),
                    rejects["reason"].str.split(":").str[0].value_counts().to_dict())
    if not kept.any():
        err = EmptyDataError("No labelled point could be assigned to a tile.")
        err.rejects = rejects
        raise err

    out = df.loc[kept].copy()
    out["image_id"] = new_id[kept].to_numpy()
    out = out.reset_index(drop=True)

    tile_index = pd.concat(index_parts, ignore_index=True)
    counts = out["image_id"].value_counts()
    tile_index["n_points"] = tile_index["tile_id"].map(counts).fillna(0).astype(int)
    tile_dir.mkdir(parents=True, exist_ok=True)
    tile_index.to_csv(tile_dir / "tile_index_all.csv", index=False)

    tile_paths = dict(zip(tile_index["tile_id"], tile_index["path"]))
    log.info("Tiled inputs ready: %d points in %d tiles", len(out), len(tile_paths))
    return TiledInputs(out, tile_paths, tile_index, rejects)
