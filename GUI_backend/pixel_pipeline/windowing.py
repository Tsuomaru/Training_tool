"""
windowing.py  -  work with just ONE WINDOW (sub-area) of a big image
===================================================================
Pick a rectangle of the original image, cut it out as its own small GeoTIFF, and run the
pipeline on that crop only. Nothing outside the window is read, trained on or predicted.

Three ways to say where the window is (give exactly one)
--------------------------------------------------------
    window=(col_off, row_off, width, height)     pixels of the ORIGINAL image
    bounds=(minx, miny, maxx, maxy)              map coordinates (CRS: bounds_crs, default = the image's)
    center=(x, y), size=(width, height)          map coordinates of the centre + pixel size
                                                 (CRS: center_crs; `size` may be one int for a square)
`pad` grows the window by that many pixels on every side. Windows are always clipped to the image.

The crop keeps the original CRS and a correct transform, so point coordinates do NOT change:
the crop is simply a smaller image with the same map coordinates.

Main entry points
-----------------
    resolve_window(img, window=..., bounds=..., center=..., size=..., pad=0)  -> rasterio Window
    crop_image(src_path, out_path, window)                                    -> writes the crop
    plot_window(src_path, windows, save_path)                                 -> picture of where it sits
    prepare_windowed_inputs(records, images, window_dir, ...)                 -> inputs for run_pipeline
    (run_pipeline_windowed in main.py does all of this and trains in one call)

Mapping back to the full image
------------------------------
Every crop is listed in `window_index.csv` (col_off, row_off, width, height). A pixel at (x, y)
inside the crop is at (x + col_off, y + row_off) in the original image. Easting/northing values are
identical in both.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
import rasterio
from rasterio.windows import Window, transform as window_transform

from .common import (
    RAW_COLUMNS,
    CoordinateSystemError,
    EmptyDataError,
    ImageAccessError,
    PipelineError,
    log,
)
from .extraction import _parse_coordinate
from .preparation import ImageRegistry, ImageSource, coords_to_pixel_float, coords_to_pixels
from .tiling import _as_records_frame


# ======================================================================================
# 1. Say where the window is
# ======================================================================================
def resolve_window(
    img: ImageSource,
    *,
    window: Sequence[int] | Window | None = None,
    bounds: Sequence[float] | None = None,
    bounds_crs: Any = None,
    center: Sequence[float] | None = None,
    size: int | Sequence[int] | None = None,
    center_crs: Any = None,
    pad: int = 0,
) -> Window:
    """
    Turn one of the three window descriptions into an integer pixel Window, clipped to the image.
    Raises PipelineError if the description is missing/ambiguous or the window misses the image.
    """
    given = [name for name, v in (("window", window), ("bounds", bounds), ("center", center)) if v is not None]
    if len(given) != 1:
        raise PipelineError(f"Give exactly one of window=, bounds= or center=+size= (got {given or 'none'}).")

    if window is not None:
        w = window if isinstance(window, Window) else Window(*window)
        c0, r0, c1, r1 = int(w.col_off), int(w.row_off), int(w.col_off + w.width), int(w.row_off + w.height)

    elif bounds is not None:
        minx, miny, maxx, maxy = (float(v) for v in bounds)
        if not (minx < maxx and miny < maxy):
            raise PipelineError("bounds must be (minx, miny, maxx, maxy) with minx < maxx and miny < maxy.")
        corners = np.array([[minx, miny], [minx, maxy], [maxx, miny], [maxx, maxy]], dtype=float)
        cols, rows, _ = coords_to_pixel_float(corners, img, coord_system="auto", source_crs=bounds_crs)
        c0, c1 = int(np.floor(cols.min())), int(np.ceil(cols.max()))
        r0, r1 = int(np.floor(rows.min())), int(np.ceil(rows.max()))

    else:
        if size is None:
            raise PipelineError("center= needs size= (pixels), e.g. size=2000 or size=(2000, 1500).")
        sw, sh = (int(size), int(size)) if np.isscalar(size) else (int(size[0]), int(size[1]))
        if sw <= 0 or sh <= 0:
            raise PipelineError("size must be positive.")
        cols, rows, _ = coords_to_pixel_float(np.array([center], dtype=float), img,
                                              coord_system="auto", source_crs=center_crs)
        cx, cy = int(np.floor(cols[0])), int(np.floor(rows[0]))
        c0, r0 = cx - sw // 2, cy - sh // 2
        c1, r1 = c0 + sw, r0 + sh

    c0, r0, c1, r1 = c0 - pad, r0 - pad, c1 + pad, r1 + pad
    c0, r0, c1, r1 = max(c0, 0), max(r0, 0), min(c1, img.width), min(r1, img.height)
    if c1 <= c0 or r1 <= r0:
        raise PipelineError(f"The window does not overlap the image ({img.width} x {img.height} px).")
    return Window(c0, r0, c1 - c0, r1 - r0)


def window_around_points(
    records: Any,
    img: ImageSource,
    image_id: Any,
    *,
    pad: int = 100,
    coord_system: str = "auto",
    source_crs: Any = None,
) -> Window:
    """The smallest window (plus `pad` pixels) that contains every labelled point of `image_id`."""
    df = _as_records_frame(records)
    df = df[df["image_id"].astype(str) == str(image_id)]
    parsed = df["coordinates"].map(_parse_coordinate).dropna()
    if parsed.empty:
        raise EmptyDataError(f"No usable points for image_id={image_id!r}.")
    xi, yi, _ = coords_to_pixels(np.array(parsed.tolist(), dtype=float), img,
                                 coord_system=coord_system, source_crs=source_crs)
    ok = (xi >= 0) & (xi < img.width) & (yi >= 0) & (yi < img.height)
    if not ok.any():
        raise PipelineError("None of the points fall inside the image.")
    return resolve_window(img, window=(int(xi[ok].min()), int(yi[ok].min()),
                                       int(xi[ok].max() - xi[ok].min() + 1),
                                       int(yi[ok].max() - yi[ok].min() + 1)), pad=pad)


# ======================================================================================
# 2. Cut the window out
# ======================================================================================
def crop_image(
    src_path: str | Path,
    out_path: str | Path,
    window: Window,
    *,
    compress: str | None = "deflate",
    strip_rows: int = 1024,
    overwrite: bool = False,
) -> Path:
    """
    Write `window` of `src_path` as a georeferenced GeoTIFF (same CRS, bands, dtype, nodata).
    The window is copied in horizontal strips, so memory use stays small even for a big window.
    An existing crop is reused unless overwrite=True.
    """
    src_path, out_path = Path(src_path), Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and not overwrite:
        log.info("Reusing existing crop %s", out_path)
        return out_path

    with rasterio.open(src_path) as src:
        profile = src.profile.copy()
        profile.update(driver="GTiff", width=int(window.width), height=int(window.height),
                       transform=window_transform(window, src.transform), BIGTIFF="IF_SAFER")
        for k in ("blockxsize", "blockysize", "tiled"):
            profile.pop(k, None)
        if compress:
            profile.update(compress=compress)
        if min(window.width, window.height) >= 256:
            profile.update(tiled=True, blockxsize=256, blockysize=256)
        tmp = out_path.with_suffix(".part")
        with rasterio.open(tmp, "w", **profile) as dst:
            for r in range(0, int(window.height), strip_rows):
                h = min(strip_rows, int(window.height) - r)
                strip = Window(window.col_off, window.row_off + r, window.width, h)
                dst.write(src.read(window=strip), window=Window(0, r, window.width, h))
    tmp.replace(out_path)
    log.info("Wrote crop %s (%d x %d px)", out_path.name, window.width, window.height)
    return out_path


def plot_window(src_path: str | Path, windows: Mapping[str, Window] | Window, save_path: str | Path | None = None,
                *, band_map: Mapping[str, int] | None = None, max_size: int = 1200):
    """Down-sampled picture of the whole image with the window(s) outlined, to check your choice."""
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    img = ImageSource(src_path, band_map)
    if isinstance(windows, Window):
        windows = {"window": windows}
    fig, ax = plt.subplots(figsize=(8, 8 * img.height / max(img.width, 1)))
    ax.imshow(img.read_rgb_preview(max_size), extent=(0, img.width, img.height, 0))
    for name, w in windows.items():
        ax.add_patch(Rectangle((w.col_off, w.row_off), w.width, w.height, fill=False, ec="red", lw=2))
        ax.text(w.col_off, w.row_off, f" {name}", color="red", va="bottom", fontsize=9)
    ax.set_title(f"{Path(src_path).name}  ({img.width} x {img.height} px)")
    fig.tight_layout()
    if save_path:
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(save_path, dpi=120)
    return fig


# ======================================================================================
# 3. Pipeline glue: crop the image, keep only the points inside it
# ======================================================================================
@dataclass
class WindowedInputs:
    """Ready-to-use inputs for run_pipeline, restricted to the window."""
    records: pd.DataFrame            # image_id, pixel_id, coordinates, label  (only points inside the window)
    images: dict[str, str]           # image_id -> path of the CROP
    windows: dict[Any, Window]       # image_id -> window in ORIGINAL-image pixels
    window_index: pd.DataFrame       # image_id, crop path, col_off, row_off, width, height, n_points
    rejects: pd.DataFrame            # points left out, with `reason` (outside_window, ...)


def prepare_windowed_inputs(
    records: Any,
    images: Mapping[Any, str | Path | ImageSource],
    window_dir: str | Path = "windows",
    *,
    window: Sequence[int] | Window | None = None,
    bounds: Sequence[float] | None = None,
    bounds_crs: Any = None,
    center: Sequence[float] | None = None,
    size: int | Sequence[int] | None = None,
    center_crs: Any = None,
    pad: int = 0,
    around_points: bool = False,
    coord_system: str = "auto",
    source_crs: Any = None,
    band_map: Mapping[str, int] | None = None,
    overwrite: bool = False,
) -> WindowedInputs:
    """
    Cut the same window out of every image in `images` and keep only the labelled points inside it.

    Choose the window with window= / bounds= / center=+size=, or with around_points=True to use the
    box that tightly encloses each image's labelled points (plus `pad`). The same window description
    is applied to every image in `images`; to use different windows per image, call this once per
    image.

    Points outside the window are NOT errors: they are listed in `rejects` as outside_window, so
    you can see how many were left out. image_ids are unchanged, only the image path points at the
    crop, so everything downstream (run_pipeline, apply_model, predict_image) works as usual.
    """
    if around_points and any(v is not None for v in (window, bounds, center)):
        raise PipelineError("around_points=True cannot be combined with window=, bounds= or center=.")
    df = _as_records_frame(records)
    if df.empty:
        raise EmptyDataError("No records supplied.")
    window_dir = Path(window_dir)
    registry = ImageRegistry(images, band_map)

    parsed = df["coordinates"].map(_parse_coordinate)
    keep = pd.Series(False, index=df.index)
    rejected: list[pd.DataFrame] = []
    index_rows: list[dict] = []
    out_images: dict[str, str] = {}
    out_windows: dict[Any, Window] = {}

    def reject(idx, reason: str) -> None:
        """Collect window preparation rejects with their validation reason."""
        if len(idx):
            rejected.append(df.loc[idx].assign(reason=reason))

    reject(df.index[parsed.isna()], "invalid_coordinates")
    known = {str(k) for k in images}
    reject(df.index[parsed.notna() & ~df["image_id"].astype(str).isin(known)], "image_unavailable: not in `images`")

    for image_id in images:
        grp = df[(df["image_id"].astype(str) == str(image_id)) & parsed.notna()]
        try:
            img = registry.get(image_id)
            if around_points:
                win = window_around_points(df, img, image_id, pad=pad,
                                           coord_system=coord_system, source_crs=source_crs)
            else:
                win = resolve_window(img, window=window, bounds=bounds, bounds_crs=bounds_crs,
                                     center=center, size=size, center_crs=center_crs, pad=pad)
            if len(grp):
                coords = np.array(parsed.loc[grp.index].tolist(), dtype=float)
                xi, yi, _ = coords_to_pixels(coords, img, coord_system=coord_system, source_crs=source_crs)
                inside = ((xi >= win.col_off) & (xi < win.col_off + win.width)
                          & (yi >= win.row_off) & (yi < win.row_off + win.height))
            else:
                inside = np.zeros(0, dtype=bool)
        except ImageAccessError as exc:
            log.error("image %r unavailable: %s", image_id, exc)
            reject(grp.index, f"image_unavailable: {exc}")
            continue
        except (CoordinateSystemError, EmptyDataError) as exc:
            log.error("image %r: %s", image_id, exc)
            reject(grp.index, f"coordinate_error: {exc}")
            continue
        except PipelineError as exc:
            log.error("image %r: %s", image_id, exc)
            reject(grp.index, f"window_error: {exc}")
            continue

        reject(grp.index[~inside], "outside_window")
        keep.loc[grp.index[inside]] = True

        safe = re.sub(r"[^\w.-]+", "_", str(image_id))
        crop_path = window_dir / f"{safe}_c{int(win.col_off):06d}_r{int(win.row_off):06d}_{int(win.width)}x{int(win.height)}.tif"
        crop_image(img.path, crop_path, win, overwrite=overwrite)
        out_images[str(image_id)] = str(crop_path)
        out_windows[image_id] = win
        index_rows.append(dict(image_id=image_id, path=str(crop_path), col_off=int(win.col_off),
                               row_off=int(win.row_off), width=int(win.width), height=int(win.height),
                               n_points=int(inside.sum())))
        log.info("image %r: window col=%d row=%d %d x %d px, %d of %d points inside",
                 image_id, win.col_off, win.row_off, win.width, win.height, int(inside.sum()), len(grp))

    rejects = (pd.concat(rejected, ignore_index=True) if rejected
               else pd.DataFrame(columns=RAW_COLUMNS + ["reason"]))
    if len(rejects):
        log.warning("Windowing left out %d/%d points: %s", len(rejects), len(df),
                    rejects["reason"].str.split(":").str[0].value_counts().to_dict())
    if not keep.any():
        err = EmptyDataError("No labelled point falls inside the window. "
                             "Check the window, or use around_points=True.")
        err.rejects = rejects
        raise err

    index = pd.DataFrame(index_rows)
    window_dir.mkdir(parents=True, exist_ok=True)
    index.to_csv(window_dir / "window_index.csv", index=False)
    return WindowedInputs(df.loc[keep].reset_index(drop=True), out_images, out_windows, index, rejects)
