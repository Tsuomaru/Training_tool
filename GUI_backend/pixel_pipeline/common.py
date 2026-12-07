"""
common.py
=========
Shared configuration, exceptions and small helpers used by every stage.

Conventions / assumptions (change the constants below if yours differ)
----------------------------------------------------------------------
* A coordinate pair is (x, y) = (easting, northing) for projected CRSs such as UTM,
  or (longitude, latitude) for geographic coordinates.  Pixel x = column, pixel y = row.
* Images are GeoTIFFs. Default band order is 1=R, 2=G, 3=B, 4=NIR (override with `band_map`).
* "Projected" coordinates are assumed to be in the SAME CRS as the image (e.g. the image's UTM zone).
  If points arrive in a different CRS, pass `source_crs="EPSG:xxxx"`.
* Bad rows never crash the run; they are collected in a `rejects` DataFrame with a reason.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

import numpy as np
import pandas as pd

log = logging.getLogger("pixel_pipeline")

# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------
RAW_COLUMNS = ["image_id", "pixel_id", "coordinates", "label"]
FEATURE_COLUMNS = ["R", "G", "B", "grayscale", "NDVI", "NIR"]          # columns fed to the model
FEATURE_TABLE_COLUMNS = ["image_id", "pixel_id", "xy", "x", "y",
                         "R", "G", "B", "grayscale", "NDVI", "NIR", "label"]
DEFAULT_LABEL_MAP: dict[int, str] = {1: "grass", 2: "tree", 3: "roof"}
# TODO: change this so a label mapping can be added, rather than trained on only the given labels
DEFAULT_BAND_MAP: dict[str, int] = {"R": 1, "G": 2, "B": 3, "NIR": 4}  # 1-based raster band indexes
BAND_NAMES = ("R", "G", "B", "NIR")


# --------------------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------------------
class PipelineError(Exception):
    """Base class for all pipeline errors."""


class SchemaError(PipelineError):
    """Input does not have the expected (image_id, pixel_id, coordinates, label) shape."""


class EmptyDataError(PipelineError):
    """Nothing usable is left. `.rejects` holds the rejected rows when available."""

    rejects: pd.DataFrame | None = None


class CoordinateSystemError(PipelineError):
    """Coordinates cannot be interpreted or transformed for the given image."""


class ImageAccessError(PipelineError):
    """Image file is missing, unreadable, or lacks required bands."""


# --------------------------------------------------------------------------------------
# Shared helper
# --------------------------------------------------------------------------------------
def encode_labels(labels: pd.Series, label_map: Mapping[int, str]) -> pd.Series:
    """Map labels (ints *or* names, case-insensitive) to the numeric ids in `label_map`.
    Unknown / missing labels become <NA>."""
    valid_ids = {int(k) for k in label_map}
    name_to_id = {str(v).strip().lower(): int(k) for k, v in label_map.items()}

    def one(v: Any):
        """Convert one label value to its configured numeric class ID."""
        if v is None or (np.isscalar(v) and pd.isna(v)):
            return pd.NA
        if isinstance(v, (int, np.integer, float, np.floating)) and not isinstance(v, bool):
            return int(v) if float(v).is_integer() and int(v) in valid_ids else pd.NA
        s = str(v).strip().lower()
        if s in name_to_id:
            return name_to_id[s]
        try:
            return int(s) if int(s) in valid_ids else pd.NA
        except ValueError:
            return pd.NA

    return pd.Series([one(v) for v in labels], index=labels.index, dtype="Int64")
