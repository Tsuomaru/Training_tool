"""
main.py
=======
Point/polygon labels  ->  pixel features  ->  Random Forest  ->  predictions + metrics + plots.

Wires the four stage modules together:
    1. extraction.py     build_raw_dataframe(), densify_polygon()
    2. preparation.py    build_feature_dataframe(), coords_to_pixels(), ...
    3. ml_engine.py      train_random_forest()
    4. export.py         predict(), evaluate(), plot_predictions(), write_outputs()
    (tiling.py           optional: cut huge images into tiles so training fits in memory)
    (windowing.py        optional: work with just one window (sub-area) of a big image)

Usage
-----
    from pixel_pipeline.main import run_pipeline, run_pipeline_tiled, run_pipeline_windowed, apply_model
    result = run_pipeline(records, {"img1": "img1.tif"}, output_dir="pipeline_output")
    result = run_pipeline_tiled(records, {"img1": "huge.tif"}, tile_dir="tiles")   # large images
    preds, rejects = apply_model("pipeline_output/model.joblib", new_records, {"img1": "img1.tif"})
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

from .common import DEFAULT_LABEL_MAP
from .export import evaluate, predict, write_outputs
from .extraction import build_raw_dataframe
from .ml_engine import ModelBundle, TrainingConfig, TrainingResult, train_random_forest
from .preparation import ImageRegistry, ImageSource, build_feature_dataframe
from .tiling import prepare_tiled_inputs
from .windowing import prepare_windowed_inputs


@dataclass
class PipelineResult:
    raw: pd.DataFrame
    features: pd.DataFrame
    rejects: pd.DataFrame
    training: TrainingResult
    predictions: pd.DataFrame
    metrics: dict[str, Any]
    output_dir: Path
    tile_index: pd.DataFrame | None = None      # only set by run_pipeline_tiled
    window_index: pd.DataFrame | None = None    # only set by run_pipeline_windowed


def run_pipeline(
    records: Iterable[Sequence[Any]] | pd.DataFrame,
    images: Mapping[Any, str | Path | ImageSource],
    *,
    label_map: Mapping[int, str] | None = None,
    coord_system: str = "auto",
    source_crs: Any = None,
    band_map: Mapping[str, int] | None = None,
    split: str = "auto",
    test_size: float = 0.25,
    block_size: int = 64,
    rf_params: Mapping[str, Any] | None = None,
    config: TrainingConfig | None = None,
    output_dir: str | Path = "pipeline_output",
    make_plots: bool = True,
) -> PipelineResult:
    """Stages 1 -> 4 in one call; writes model, tables, metrics and plots to `output_dir`."""
    label_map = dict(label_map or DEFAULT_LABEL_MAP)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    registry = ImageRegistry(images, band_map)

    # Stage 1: extraction
    raw, rej1 = build_raw_dataframe(records, label_map=label_map)

    # Stage 2: preparation
    feats, rej2 = build_feature_dataframe(raw, registry, coord_system=coord_system,
                                          source_crs=source_crs, label_map=label_map)
    rejects = pd.concat([rej1, rej2], ignore_index=True)

    # Stage 3: ML engine
    training = train_random_forest(feats, label_map=label_map, split=split, test_size=test_size,
                                   block_size=block_size, rf_params=rf_params, config=config)

    # Stage 4: export
    preds = predict(training.bundle, feats, training.split)
    metrics = {s: m for s in ("test", "train")
               if (m := evaluate(preds[preds["split"] == s], label_map))}
    write_outputs(out, training=training, features=feats, predictions=preds, rejects=rejects,
                  metrics=metrics, registry=registry, label_map=label_map, make_plots=make_plots)
    return PipelineResult(raw, feats, rejects, training, preds, metrics, out)


def run_pipeline_tiled(
    records: Iterable[Sequence[Any]] | pd.DataFrame,
    images: Mapping[Any, str | Path | ImageSource],
    *,
    tile_dir: str | Path = "tiles",
    tile_size: int = 2048,
    overlap: int = 0,
    overwrite_tiles: bool = False,
    label_map: Mapping[int, str] | None = None,
    coord_system: str = "auto",
    source_crs: Any = None,
    band_map: Mapping[str, int] | None = None,
    split: str = "auto",
    test_size: float = 0.25,
    block_size: int = 64,
    rf_params: Mapping[str, Any] | None = None,
    config: TrainingConfig | None = None,
    output_dir: str | Path = "pipeline_output",
    make_plots: bool = False,
) -> PipelineResult:
    """
    Same as run_pipeline, for images too big to read around all their points at once.

    Each big image is cut into `tile_size` x `tile_size` tiles (only tiles that contain labelled
    points are written to `tile_dir`), and every tile is then treated as its own image. With 3 or
    more tiles, split="auto" holds out WHOLE TILES for testing, which is a stricter test than
    splitting inside one image. Use split="spatial_block" for a gentler, more balanced split.

    `images` maps image_id -> path of the BIG image. Plots are off by default because there is
    one plot per tile.
    """
    tiled = prepare_tiled_inputs(records, images, tile_dir, tile_size=tile_size, overlap=overlap,
                                 coord_system=coord_system, source_crs=source_crs,
                                 band_map=band_map, overwrite=overwrite_tiles)
    result = run_pipeline(tiled.records, tiled.images, label_map=label_map,
                          coord_system=coord_system, source_crs=source_crs, band_map=band_map,
                          split=split, test_size=test_size, block_size=block_size,
                          rf_params=rf_params, config=config, output_dir=output_dir,
                          make_plots=make_plots)
    if len(tiled.rejects):                      # include points the tiling step could not place
        result.rejects = pd.concat([tiled.rejects, result.rejects], ignore_index=True)
        result.rejects.to_csv(result.output_dir / "rejected_rows.csv", index=False)
    tiled.tile_index.to_csv(result.output_dir / "tile_index.csv", index=False)
    result.tile_index = tiled.tile_index
    return result


def run_pipeline_windowed(
    records: Iterable[Sequence[Any]] | pd.DataFrame,
    images: Mapping[Any, str | Path | ImageSource],
    *,
    window: Sequence[int] | None = None,
    bounds: Sequence[float] | None = None,
    bounds_crs: Any = None,
    center: Sequence[float] | None = None,
    size: int | Sequence[int] | None = None,
    center_crs: Any = None,
    pad: int = 0,
    around_points: bool = False,
    window_dir: str | Path = "windows",
    overwrite_window: bool = False,
    label_map: Mapping[int, str] | None = None,
    coord_system: str = "auto",
    source_crs: Any = None,
    band_map: Mapping[str, int] | None = None,
    split: str = "auto",
    test_size: float = 0.25,
    block_size: int = 64,
    rf_params: Mapping[str, Any] | None = None,
    config: TrainingConfig | None = None,
    output_dir: str | Path = "pipeline_output",
    make_plots: bool = True,
) -> PipelineResult:
    """
    Same as run_pipeline, but on ONE WINDOW of the original image.

    The window is cut out as its own small GeoTIFF in `window_dir` and only the labelled points
    inside it are used. Choose it with window=(col_off, row_off, width, height) in original-image
    pixels, bounds=(minx, miny, maxx, maxy) in map coordinates, center=(x, y) + size=pixels, or
    around_points=True for the tight box around the labelled points. `pad` adds a margin.

    `images` maps image_id -> path of the ORIGINAL image. `result.window_index` records where each
    crop sits in the original image (col_off, row_off, width, height).
    """
    win = prepare_windowed_inputs(records, images, window_dir, window=window, bounds=bounds,
                                  bounds_crs=bounds_crs, center=center, size=size,
                                  center_crs=center_crs, pad=pad, around_points=around_points,
                                  coord_system=coord_system, source_crs=source_crs,
                                  band_map=band_map, overwrite=overwrite_window)
    result = run_pipeline(win.records, win.images, label_map=label_map, coord_system=coord_system,
                          source_crs=source_crs, band_map=band_map, split=split, test_size=test_size,
                          block_size=block_size, rf_params=rf_params, config=config,
                          output_dir=output_dir, make_plots=make_plots)
    if len(win.rejects):                        # points left out because they are outside the window
        result.rejects = pd.concat([win.rejects, result.rejects], ignore_index=True)
        result.rejects.to_csv(result.output_dir / "rejected_rows.csv", index=False)
    win.window_index.to_csv(result.output_dir / "window_index.csv", index=False)
    result.window_index = win.window_index
    return result


def apply_model(
    model_path: str | Path,
    records: Iterable[Sequence[Any]] | pd.DataFrame,
    images: Mapping[Any, str | Path | ImageSource],
    *,
    coord_system: str = "auto",
    source_crs: Any = None,
    band_map: Mapping[str, int] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Apply a saved model to new points (labels optional). Returns (predictions, rejects)."""
    bundle = ModelBundle.load(model_path)
    raw, rej1 = build_raw_dataframe(records, label_map=bundle.label_map, require_label=False)
    feats, rej2 = build_feature_dataframe(raw, ImageRegistry(images, band_map), coord_system=coord_system,
                                          source_crs=source_crs, label_map=bundle.label_map)
    return predict(bundle, feats), pd.concat([rej1, rej2], ignore_index=True)
