from __future__ import annotations

import base64
import csv
import json
import math
import os
import sqlite3
import tempfile
import uuid
from io import BytesIO
from pathlib import Path

import numpy as np
import rasterio
from flask import Flask, jsonify, request, send_from_directory, session
import hashlib
from PIL import Image
from rasterio.enums import Resampling
from ImageProcessing import read_tiff, convert_annotation_to_pixels
from database import DB_PATH, get_connection, initialize_database
from auth import auth, login_required
from projects import projects
from ml_integration import train_project, apply_project_model
import shutil
from werkzeug.datastructures import FileStorage
from flask import Response
from rasterio.io import MemoryFile
from rasterio.windows import Window

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ["FLASK_SECRET_KEY"]
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

app.register_blueprint(auth, url_prefix="/api/auth")
app.register_blueprint(projects, url_prefix="/api/projects")

IMAGE_STORAGE_PATH = Path(
    os.environ.get(
        "TRAINING_TOOL_IMAGE_STORAGE_PATH",
        Path(__file__).parent / "project_images",
    )
)
ML_OUTPUT_PATH = (
    Path(__file__).resolve().parent / "ml_outputs"
)
PROJECT_FILES_DIR = (
    Path(__file__).resolve().parent / "project_files"
)
ANNOTATION_TYPES = {"Point": "Point", "Line": "LineString", "Polygon": "Polygon"}


def valid_position(position):
    """Return whether a position is a finite two-coordinate numeric list."""
    return (
        isinstance(position, list)
        and len(position) >= 2
        and all(
            isinstance(coordinate, (int, float))
            and not isinstance(coordinate, bool)
            and math.isfinite(coordinate)
            for coordinate in position
        )
    )


def valid_geometry_coordinates(geometry_type, coordinates):
    """Validate coordinates for point, line, and polygon annotations."""
    if geometry_type == "Point":
        return valid_position(coordinates)
    if geometry_type == "LineString":
        return (
            isinstance(coordinates, list)
            and len(coordinates) >= 2
            and all(valid_position(position) for position in coordinates)
        )
    if geometry_type == "Polygon":
        return (
            isinstance(coordinates, list)
            and bool(coordinates)
            and all(
                isinstance(ring, list)
                and len(ring) >= 4
                and all(valid_position(position) for position in ring)
                and ring[0] == ring[-1]
                for ring in coordinates
            )
        )
    return False
def create_full_resolution_edges(input_path):
    """Create a full-resolution, single-band edge GeoTIFF in bounded memory.

    For categorical overlays, edge pixels are pixels whose valid neighboring
    class differs from the center class. Processing is windowed so the entire
    raster is never loaded into RAM.
    """
    with rasterio.open(input_path) as src:
        if src.count < 1:
            raise ValueError("The overlay TIFF has no raster bands")

        profile = src.profile.copy()
        profile.update(
            driver="GTiff",
            count=1,
            dtype="uint8",
            nodata=0,
            tiled=True,
            blockxsize=512,
            blockysize=512,
            compress="deflate",
            predictor=2
        )

        memory_file = MemoryFile()
        dst = memory_file.open(**profile)
        try:
            # Process manageable tiles with a one-pixel halo around each tile.
            tile_size = 512
            for row_off in range(0, src.height, tile_size):
                height = min(tile_size, src.height - row_off)
                for col_off in range(0, src.width, tile_size):
                    width = min(tile_size, src.width - col_off)

                    read_row = max(0, row_off - 1)
                    read_col = max(0, col_off - 1)
                    read_bottom = min(src.height, row_off + height + 1)
                    read_right = min(src.width, col_off + width + 1)
                    read_window = Window(
                        read_col, read_row, read_right - read_col, read_bottom - read_row
                    )
                    band = src.read(1, window=read_window, masked=True)
                    values = np.asarray(band.filled(0))
                    valid = (~np.ma.getmaskarray(band)) & (values != 0)

                    # Pad once so every tile, including image borders, has a
                    # consistent one-pixel neighborhood around its core.
                    values = np.pad(values, 1, mode="constant", constant_values=0)
                    valid = np.pad(valid, 1, mode="constant", constant_values=False)
                    y0 = row_off - read_row + 1
                    x0 = col_off - read_col + 1
                    core = values[y0:y0 + height, x0:x0 + width]
                    core_valid = valid[y0:y0 + height, x0:x0 + width]
                    edges = np.zeros((height, width), dtype=np.uint8)

                    # Mark both sides of class boundaries, ignoring NoData (0).
                    neighbors = (
                        (values[y0 - 1:y0 + height - 1, x0:x0 + width],
                         valid[y0 - 1:y0 + height - 1, x0:x0 + width]),
                        (values[y0 + 1:y0 + height + 1, x0:x0 + width],
                         valid[y0 + 1:y0 + height + 1, x0:x0 + width]),
                        (values[y0:y0 + height, x0 - 1:x0 + width - 1],
                         valid[y0:y0 + height, x0 - 1:x0 + width - 1]),
                        (values[y0:y0 + height, x0 + 1:x0 + width + 1],
                         valid[y0:y0 + height, x0 + 1:x0 + width + 1]),
                    )
                    for neighbor_values, neighbor_valid in neighbors:
                        edges |= (core_valid & neighbor_valid & (core != neighbor_values)).astype(np.uint8) * 255

                    dst.write(edges, 1, window=Window(col_off, row_off, width, height))
            dst.close()
            return memory_file
        except Exception:
            dst.close()
            memory_file.close()
            raise



def make_image_response(
    file_path: Path,
    filename: str,
    project_id: str
) -> dict:
    """Build raster metadata and browser preview information for a project image."""
    info = read_tiff(file_path)

    preview_dir = (
        Path(__file__).resolve().parent
        / "previews"
        / str(uuid.UUID(project_id))
    )

    preview_dir.mkdir(parents=True, exist_ok=True)

    # Generate a unique preview filename
    file_key = f"{file_path.resolve()}:{file_path.stat().st_mtime_ns}"
    preview_name = hashlib.sha256(
        file_key.encode()
    ).hexdigest() + ".png"

    preview_path = preview_dir / preview_name

    with rasterio.open(file_path) as image:
        preview_width = image.width
        preview_height = image.height

        # Only generate the PNG if it does not already exist
        if not preview_path.exists():

            band_indexes = list(
                range(1, min(image.count, 3) + 1)
            )

            channels = []

            for index in band_indexes:
                band = image.read(index, out_dtype="float32")

                low, high = np.percentile(
                    band[::10, ::10], [2, 98]
                )

                if high > low:
                    band -= np.float32(low)
                    band /= np.float32(high - low)
                    band *= 255
                    np.clip(band, 0, 255, out=band)
                else:
                    band.fill(0)

                channels.append(band.astype(np.uint8))
                del band

            if len(channels) == 1:
                preview = Image.fromarray(
                    channels[0], mode="L"
                )
            else:
                while len(channels) < 3:
                    channels.append(channels[-1])

                preview = Image.fromarray(
                    np.stack(channels, axis=-1),
                    mode="RGB"
                )

            temporary_path = preview_path.with_suffix(".tmp")

            preview.save(temporary_path, format="PNG")
            temporary_path.replace(preview_path)

    return {
        "filename": filename,
        **info,
        "preview": f"/api/previews/{project_id}/{preview_name}",
        "preview_width": preview_width,
        "preview_height": preview_height,
    }

def project_image_path(project_id: str, stored_path: str) -> Path:
    """Resolve a stored image path while ensuring it remains inside the project folder."""
    project_folder = (IMAGE_STORAGE_PATH / str(uuid.UUID(project_id))).resolve()
    image_path = (IMAGE_STORAGE_PATH / stored_path).resolve()
    if image_path.parent != project_folder:
        raise ValueError("Invalid stored image path")
    return image_path


def validate_annotations(value, valid_label_ids=None):
    """Normalize persisted annotations and validate their IDs, labels, and geometries."""
    if not isinstance(value, list):
        raise ValueError("annotations must be a list")

    normalized = []
    seen_ids = set()
    for annotation in value:
        if not isinstance(annotation, dict):
            raise ValueError("Each annotation must be an object")

        annotation_id = annotation.get("id")
        annotation_type = annotation.get("type")
        geometry = annotation.get("geometry")
        projection = annotation.get("projection")
        label_id = annotation.get("labelId")
        if label_id is not None and (not isinstance(label_id, str) or not label_id.strip()
            or (valid_label_ids is not None and label_id not in valid_label_ids)):
            raise ValueError("Annotation labelId must identify a label in this project")
        if not isinstance(annotation_id, str) or not annotation_id.strip():
            raise ValueError("Each annotation must have an id")
        if annotation_id in seen_ids:
            raise ValueError("Annotation ids must be unique")
        if annotation_type not in ANNOTATION_TYPES:
            raise ValueError("Annotation type must be Point, Line, or Polygon")
        if (
            not isinstance(geometry, dict)
            or geometry.get("type") != ANNOTATION_TYPES[annotation_type]
            or not valid_geometry_coordinates(
                ANNOTATION_TYPES[annotation_type], geometry.get("coordinates")
            )
        ):
            raise ValueError(f"Invalid geometry for {annotation_type}")
        if not isinstance(projection, str) or not projection.strip():
            raise ValueError("Each annotation must include its map projection")

        try:
            geometry_json = json.dumps(geometry, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("Annotation geometry must contain valid JSON values") from error

        seen_ids.add(annotation_id)
        normalized.append(
            (annotation_id, annotation_type, geometry_json, projection, label_id)
        )
    return normalized


def validate_label_classes(value):
    """Validate label classes and unique parent/subclass identifiers."""
    if not isinstance(value, list):
        raise ValueError("labelClasses must be a list")

    seen_class_ids = set()
    for label_class in value:
        if not isinstance(label_class, dict):
            raise ValueError("Each label class must be an object")
        class_id = label_class.get("id")
        if not isinstance(class_id, str) or not class_id.strip():
            raise ValueError("Each label class must have an id")
        if class_id in seen_class_ids:
            raise ValueError("Label class ids must be unique")
        if not isinstance(label_class.get("name"), str) or not label_class["name"].strip():
            raise ValueError("Each label class must have a name")
        subclasses = label_class.get("subclasses", [])
        if not isinstance(subclasses, list):
            raise ValueError("Label class subclasses must be a list")
        seen_subclass_ids = set()
        for subclass in subclasses:
            if not isinstance(subclass, dict):
                raise ValueError("Each subclass must be an object")
            subclass_id = subclass.get("id")
            if not isinstance(subclass_id, str) or not subclass_id.strip():
                raise ValueError("Each subclass must have an id")
            if subclass_id in seen_subclass_ids:
                raise ValueError("Subclass ids must be unique within a class")
            if not isinstance(subclass.get("name"), str) or not subclass["name"].strip():
                raise ValueError("Each subclass must have a name")
            seen_subclass_ids.add(subclass_id)
        seen_class_ids.add(class_id)

    try:
        return json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("labelClasses must contain valid JSON values") from error


@app.route("/")
def home():
    """Return a lightweight backend status response."""
    return "Training Tool Backend is running!"


@app.route("/api/test")
def test():
    """Return a simple response for frontend API connectivity checks."""
    return {"message": "Connected to Flask!"}

@app.route("/api/projects/<project_id>/state", methods=["GET", "PUT"])
@login_required
def project_state(project_id):
    """Get or replace a project's saved labels and annotations."""
    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "Project not found"}), 404

    with get_connection() as connection:
        project = connection.execute(
            "SELECT * FROM projects WHERE id = ? AND user_id = ?",
            (normalized_project_id, session["user_id"]),
        ).fetchone()
        if project is None:
            return jsonify({"error": "Project not found"}), 404

        if request.method == "PUT":
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify({"error": "A JSON project state is required"}), 400
            try:
                label_classes_json = validate_label_classes(data.get("labelClasses"))
                label_ids = set()
                for label in json.loads(label_classes_json):
                    for item in [label, *label.get("subclasses", [])]:
                        if item["id"] in label_ids:
                            raise ValueError("Label ids must be unique across the project")
                        label_ids.add(item["id"])
                annotations = validate_annotations(data.get("annotations"), label_ids)
            except ValueError as error:
                return jsonify({"error": str(error)}), 400

            connection.execute(
                "DELETE FROM annotations WHERE project_id = ?",
                (normalized_project_id,),
            )
            connection.executemany(
                """
                INSERT INTO annotations
                    (id, project_id, annotation_type, geometry_json, projection, label_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        annotation_id,
                        normalized_project_id,
                        annotation_type,
                        geometry_json,
                        projection,
                        label_id,
                    )
                    for annotation_id, annotation_type, geometry_json, projection, label_id
                    in annotations
                ],
            )
            connection.execute(
                """
                INSERT INTO project_labels (project_id, label_classes_json)
                VALUES (?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    label_classes_json = excluded.label_classes_json
                """,
                (normalized_project_id, label_classes_json),
            )
            return jsonify({"saved": True})

        annotations = connection.execute(
            """
            SELECT id, annotation_type, geometry_json, projection, label_id
            FROM annotations WHERE project_id = ?
            ORDER BY rowid
            """,
            (normalized_project_id,),
        ).fetchall()
        label_row = connection.execute(
            "SELECT label_classes_json FROM project_labels WHERE project_id = ?",
            (normalized_project_id,),
        ).fetchone()
        label_classes = json.loads(label_row["label_classes_json"]) if label_row else []

    image = None
    if project["image_path"]:
        try:
            image_path = project_image_path(
                normalized_project_id, project["image_path"]
            )
            image = make_image_response(
                image_path,
                project["image_filename"],
                normalized_project_id
            )
            image.update(json.loads(project["image_metadata_json"]))
        except (OSError, ValueError, json.JSONDecodeError) as error:
            app.logger.exception("Could not load stored project image")
            return jsonify({"error": f"Could not load the saved TIFF: {error}"}), 500

    return jsonify(
        {
            "image": image,
            "annotations": [
                {
                    "id": row["id"],
                    "type": row["annotation_type"],
                    "geometry": json.loads(row["geometry_json"]),
                    "projection": row["projection"],
                    "labelId": row["label_id"],
                }
                for row in annotations
            ],
            "labelClasses": label_classes,
        }
    )

def prepare_training_data(project_id):
    """Load project annotations and convert their coordinates to raster pixel geometry."""

    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "Project not found"}), 404

    with get_connection() as connection:

        project = connection.execute(
            "SELECT * FROM projects WHERE id = ? AND user_id = ?",
            (normalized_project_id, session["user_id"]),
        ).fetchone()

        if project is None:
            return jsonify({"error": "Project not found"}), 404

        annotations = connection.execute(
            """
            SELECT id, annotation_type, geometry_json,
                   projection, label_id
            FROM annotations
            WHERE project_id = ?
            AND label_id IS NOT NULL
            """,
            (normalized_project_id,)
        ).fetchall()

        label_row = connection.execute(
            """
            SELECT label_classes_json
            FROM project_labels
            WHERE project_id = ?
            """,
            (normalized_project_id,)
        ).fetchone()

        label_classes = (
            json.loads(label_row["label_classes_json"])
            if label_row else []
        )

    if not project["image_path"]:
        return jsonify({"error": "No image uploaded"}), 400

    try:
        image_path = project_image_path(
            normalized_project_id,
            project["image_path"]
        )

        image_info = read_tiff(image_path)

        training_annotations = []

        for row in annotations:

            pixel_geometry = convert_annotation_to_pixels(
                image_path,
                json.loads(row["geometry_json"]),
                row["projection"]
            )

            training_annotations.append({
                "id": row["id"],
                "labelId": row["label_id"],
                "type": row["annotation_type"],
                "geometry": pixel_geometry
            })

    except (OSError, ValueError) as error:
        return jsonify({"error": str(error)}), 400

    return {
        "projectId": normalized_project_id,
        "imagePath": str(image_path),
        "image": {
            "width": image_info["width"],
            "height": image_info["height"],
            "bands": image_info["bands"],
            "resolution": image_info["resolution"]
        },
        "coordinateSystem": {
            "origin": "top-left",
            "units": "pixels",
            "x": "column",
            "y": "row"
        },
        "labelClasses": label_classes,
        "annotations": training_annotations
    }
@app.route("/api/projects/<project_id>/training-data", methods=["GET"])
@login_required
def get_training_data(project_id):
    """Return training-ready project metadata and pixel annotations."""

    data = prepare_training_data(project_id)

    if not isinstance(data, dict):
        return data

    data.pop("imagePath", None)

    return jsonify(data)

@app.route("/api/projects/<project_id>/train", methods=["POST"])
@login_required
def train_project_model(project_id):
    """Train and evaluate the project model, then persist its attempt metadata."""

    data = prepare_training_data(project_id)

    if not isinstance(data, dict):
        return data

    if not data["annotations"]:
        return jsonify({
            "error": "No training annotations found"
        }), 400

    attempt_id = str(uuid.uuid4())

    output_dir = (
        ML_OUTPUT_PATH
        / data["projectId"]
        / attempt_id
    )

    try:
        result = train_project(
            project_id=data["projectId"],
            image_path=data["imagePath"],
            annotations=data["annotations"],
            label_classes=data["labelClasses"],
            output_dir=output_dir
        )

        # Preserve label mappings for verification
        mapping = {
        "label_id_map": result["label_id_map"],
        "label_map": result["label_map"],
        "image_path": str(Path(data["imagePath"]).resolve()),
        "image_mtime": Path(data["imagePath"]).stat().st_mtime_ns
    }

        with open(
            output_dir / "label_mapping.json",
            "w",
            encoding="utf-8"
        ) as file:
            json.dump(mapping, file, indent=4)

        return jsonify({
            "projectId": data["projectId"],
            "attemptId": attempt_id,
            "status": "completed",
            "labelMap": result["label_map"]
        }), 200

    except ValueError as error:
        return jsonify({
            "error": str(error)
        }), 400

    except Exception:
        app.logger.exception("Model training failed")

        return jsonify({
            "error": "Model training failed. Check backend logs."
        }), 500

def make_preview(image, max_dimension=1200):
      """Create a browser preview, preserving palette colors and transparency."""
      scale = min(max_dimension / image.width, max_dimension / image.height, 1)
      preview_width = max(1, int(image.width * scale))
      preview_height = max(1, int(image.height * scale))

      # A one-band palette TIFF is a categorical/classification image. Its
      # color table carries the intended class colors and often NoData alpha.
      if image.count == 1 and image.colorinterp[0].name == "palette":
          band = image.read(
              1,
              out_shape=(preview_height, preview_width),
              resampling=Resampling.nearest,
              masked=True
          )
          values = np.asarray(band.filled(0), dtype=np.uint8)
          masked = np.ma.getmaskarray(band)

          try:
              color_table = image.colormap(1)
          except Exception:
              color_table = {}

          lut = np.zeros((256, 4), dtype=np.uint8)
          # Keep an unknown class visible rather than silently making it vanish.
          for value in range(256):
              lut[value] = (255, 0, 255, 255)
          for value, color in color_table.items():
              rgba = tuple(color)
              if len(rgba) == 3:
                  rgba = (*rgba, 255)
              lut[int(value)] = np.asarray(rgba[:4], dtype=np.uint8)

          rgba_preview = lut[values]
          rgba_preview[masked, 3] = 0
          if image.nodata is not None:
              rgba_preview[values == int(image.nodata), 3] = 0

          preview = Image.fromarray(rgba_preview, mode="RGBA")
          return preview, preview_width, preview_height, "palette"

      # For ordinary imagery, use up to the first three bands. Convert to
      # float before handling masks/NaNs so uint8 TIFFs are safe.
      band_indexes = list(range(1, min(image.count, 3) + 1))
      pixels = image.read(
          indexes=band_indexes,
          out_shape=(len(band_indexes), preview_height, preview_width),
          resampling=Resampling.bilinear,
          masked=True
      )

      channels = []
      for band in pixels:
          values = np.asarray(band.filled(0), dtype=np.float32)
          valid = (~np.ma.getmaskarray(band)) & np.isfinite(values)
          if np.any(valid):
              low, high = np.percentile(values[valid], [2, 98])
              if high > low:
                  scaled = np.clip((values - low) / (high - low) * 255, 0, 255)
              else:
                  scaled = np.zeros(values.shape, dtype=np.float32)
          else:
              scaled = np.zeros(values.shape, dtype=np.float32)
          channels.append(scaled.astype(np.uint8))

      if len(channels) == 1:
          preview = Image.fromarray(channels[0], mode="L")
      else:
          while len(channels) < 3:
              channels.append(channels[-1])
          preview = Image.fromarray(np.stack(channels, axis=-1), mode="RGB")

      return preview, preview_width, preview_height, "rgb"

def upload_overlay(uploaded_file, project_id):
    """Persist an uploaded or generated raster overlay and create a preview."""
    project_dir = PROJECT_FILES_DIR / project_id
    project_dir.mkdir(parents=True, exist_ok=True)

    asset_id = str(uuid.uuid4())
    stored_name = f"{asset_id}.tif"
    preview_name = f"{asset_id}.png"

    tif_path = project_dir / stored_name
    preview_path = project_dir / preview_name

    try:
        uploaded_file.save(tif_path)
        info = read_tiff(tif_path)

        with rasterio.open(tif_path) as image:
            preview, width, height, mode = make_preview(image)

            color_table = None
            if mode == "palette":
                color_table = {
                    str(value): list(color)
                    for value, color in image.colormap(1).items()
                }

        preview.save(preview_path, format="PNG")

        metadata = {
            **info,
            "preview_width": width,
            "preview_height": height,
            "preview_mode": mode,
            "color_table": color_table,
        }

        with get_connection() as connection:
            old_asset = connection.execute(
                """
                SELECT stored_name, preview_name
                FROM project_assets
                WHERE project_id = ? AND role = 'overlay'
                """,
                (project_id,),
            ).fetchone()

            connection.execute(
                """
                INSERT INTO project_assets
                    (id, project_id, role, filename,
                     stored_name, preview_name, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, role) DO UPDATE SET
                    id = excluded.id,
                    filename = excluded.filename,
                    stored_name = excluded.stored_name,
                    preview_name = excluded.preview_name,
                    metadata_json = excluded.metadata_json
                """,
                (
                    asset_id,
                    project_id,
                    "overlay",
                    uploaded_file.filename,
                    stored_name,
                    preview_name,
                    json.dumps(metadata),
                ),
            )

    except Exception as error:
        tif_path.unlink(missing_ok=True)
        preview_path.unlink(missing_ok=True)
        app.logger.exception("Could not save overlay")
        return jsonify({"error": str(error)}), 400

    # Remove the previous overlay after successful persistence.
    if old_asset:
        for old_name in (
            old_asset["stored_name"],
            old_asset["preview_name"],
        ):
            try:
                (project_dir / old_name).unlink(missing_ok=True)
            except OSError:
                app.logger.exception("Could not remove old overlay")

    return jsonify({
        **metadata,
        "filename": uploaded_file.filename,
        "asset_id": asset_id,
        "project_id": project_id,
        "role": "overlay",
        "preview": f"/api/project-files/{project_id}/{preview_name}",
        "url": f"/api/project-files/{project_id}/{stored_name}",
    }), 201


def sanitize_metrics(value):
    """Replace non-finite metric values with JSON-compatible nulls."""
    if isinstance(value, float) and not math.isfinite(value):
        return None

    if isinstance(value, dict):
        return {
            key: sanitize_metrics(item)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [sanitize_metrics(item) for item in value]

    return value


@app.route("/api/projects/<project_id>/analysis", methods=["GET"])
@login_required
def get_project_analysis(project_id):
    """Retrieve evaluation metrics for a completed training attempt."""

    try:
        project_id = str(uuid.UUID(project_id))
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid project ID"}), 400

    # Ensure that the project belongs to the authenticated user.
    with get_connection() as connection:
        project = connection.execute(
            "SELECT * FROM projects WHERE id = ? AND user_id = ?",
            (project_id, session["user_id"])
        ).fetchone()

    if project is None:
        return jsonify({"error": "Project not found"}), 404

    project_dir = ML_OUTPUT_PATH / project_id

    if not project_dir.is_dir():
        return jsonify({"error": "No training results available"}), 404

    requested_attempt = request.args.get("attemptId")

    # Only consider attempts with complete evaluation output.
    attempts = [
        path for path in project_dir.iterdir()
        if path.is_dir()
        and (path / "label_mapping.json").is_file()
        and (path / "training" / "metrics.json").is_file()
        and (path / "training" / "confusion_matrix_test.csv").is_file()
        and (path / "training" / "model.joblib").is_file()
    ]

    if requested_attempt:
        attempts = [
            path for path in attempts
            if path.name == requested_attempt
        ]

    if not attempts:
        return jsonify({"error": "No completed training attempt found"}), 404

    try:
        # Restrict results to attempts trained on the current image.
        image_path = project_image_path(project_id, project["image_path"])

        if image_path is None or not Path(image_path).is_file():
            return jsonify({"error": "Project image not found"}), 404

        image_path = Path(image_path).resolve()

        attempts.sort(
            key=lambda path: (
                path / "label_mapping.json"
            ).stat().st_mtime_ns,
            reverse=True
        )

        attempt_dir = None
        mapping = None

        for candidate in attempts:
            with open(
                candidate / "label_mapping.json",
                encoding="utf-8"
            ) as file:
                candidate_mapping = json.load(file)

            if (
                candidate_mapping.get("image_path") == str(image_path)
                and candidate_mapping.get("image_mtime")
                == image_path.stat().st_mtime_ns
            ):
                attempt_dir = candidate
                mapping = candidate_mapping
                break

        if attempt_dir is None:
            return jsonify({
                "error": "No training results for the current image"
            }), 404

        training_dir = attempt_dir / "training"

        with open(
            training_dir / "metrics.json",
            encoding="utf-8"
        ) as file:
            metrics = json.load(file)

        # Preserve the labels used during training.
        classes = [
            {"id": class_id, "name": name}
            for class_id, name in mapping["label_map"].items()
        ]

        # Read the test confusion matrix using its actual class names.
        matrix = {}

        with open(
            training_dir / "confusion_matrix_test.csv",
            encoding="utf-8",
            newline=""
        ) as file:
            reader = csv.reader(file)
            headers = next(reader)

            predicted_classes = [
                header.removeprefix("pred_")
                for header in headers[1:]
            ]

            for row in reader:
                actual_class = row[0].removeprefix("true_")

                matrix[actual_class] = {
                    name: int(float(value))
                    for name, value in zip(
                        predicted_classes, row[1:]
                    )
                }

        correct = sum(
            values.get(actual_class, 0)
            for actual_class, values in matrix.items()
        )

        total = sum(
            sum(values.values())
            for values in matrix.values()
        )

        test_metrics = metrics["test"]
        per_class = test_metrics["per_class"]

        class_performance = [
            {
                "id": item["id"],
                "name": item["name"],
                "precision": per_class.get(
                    item["name"], {}
                ).get("precision"),
                "recall": per_class.get(
                    item["name"], {}
                ).get("recall"),
                "f1": per_class.get(
                    item["name"], {}
                ).get("f1-score"),
                "support": per_class.get(
                    item["name"], {}
                ).get("support", 0)
            }
            for item in classes
        ]

        return jsonify(sanitize_metrics({
            "projectId": project_id,
            "attemptId": attempt_dir.name,
            "accuracy": test_metrics["accuracy"],
            "balancedAccuracy": test_metrics["balanced_accuracy"],
            "macroF1": test_metrics["macro_f1"],
            "correct": correct,
            "incorrect": total - correct,
            "total": total,
            "classes": classes,
            "classPerformance": class_performance,
            "confusionMatrix": matrix,
            "metrics": metrics
        })), 200

    except Exception:
        app.logger.exception("Could not retrieve project analysis")
        return jsonify({
            "error": "Could not retrieve project analysis"
        }), 500




@app.route("/api/projects/<project_id>/predict", methods=["POST"])
@login_required
def predict_project_model(project_id):
    """Apply a completed training attempt to the current project image."""
    payload = request.get_json(silent=True) or {}

    try:
        project_id = str(uuid.UUID(project_id))
        attempt_id = str(uuid.UUID(payload.get("attemptId", "")))
    except (ValueError, TypeError, AttributeError):
        return jsonify({"error": "Invalid project or training attempt ID"}), 400

    data = prepare_training_data(project_id)

    if not isinstance(data, dict):
        return data

    attempt_dir = ML_OUTPUT_PATH / project_id / attempt_id
    mapping_path = attempt_dir / "label_mapping.json"
    model_path = attempt_dir / "training" / "model.joblib"

    if not mapping_path.is_file() or not model_path.is_file():
        return jsonify({"error": "Completed training attempt not found"}), 404

    try:
        image_path = Path(data["imagePath"]).resolve()

        with open(mapping_path, encoding="utf-8") as file:
            mapping = json.load(file)

        if (
            mapping.get("image_path") != str(image_path)
            or mapping.get("image_mtime") != image_path.stat().st_mtime_ns
        ):
            return jsonify({
                "error": "Please train a new model for the current image"
            }), 409

        result = apply_project_model(
            image_path=image_path,
            attempt_dir=attempt_dir
        )

        current_data = prepare_training_data(project_id)

        if not isinstance(current_data, dict):
            return current_data

        current_path = Path(current_data["imagePath"]).resolve()

        if (
            current_path != image_path
            or current_path.stat().st_mtime_ns != mapping["image_mtime"]
        ):
            return jsonify({
                "error": "Source image changed during prediction"
            }), 409

        with open(result.class_raster, "rb") as file:
            overlay_file = FileStorage(
                stream=file,
                filename=result.class_raster.name,
                content_type="image/tiff"
            )

            response, status = upload_overlay(
                overlay_file,
                project_id
            )

        if status != 201:
            return response, status

        return jsonify({
            "projectId": project_id,
            "attemptId": attempt_id,
            "status": "completed",
            "overlay": response.get_json(),
            "classCounts": result.class_counts,
            "nValid": result.n_valid,
            "nNodata": result.n_nodata,
            "labelMap": mapping["label_map"]
        }), 200

    except Exception:
        app.logger.exception("Model prediction failed")
        return jsonify({
            "error": "Model prediction failed. Check backend logs."
        }), 500


@app.route("/api/upload-tiff", methods=["POST"])
@login_required
def upload_tiff():
    """Upload and register a TIFF image for a project."""
    project_id = request.form.get("project_id", "")
    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "A valid project_id is required"}), 400

    with get_connection() as connection:
        project = connection.execute(
            "SELECT * FROM projects WHERE id = ? AND user_id = ?",
            (normalized_project_id, session["user_id"]),
        ).fetchone()
        if project is None:
            return jsonify({"error": "Project not found"}), 404
        existing_annotation_count = connection.execute(
            "SELECT COUNT(*) AS count FROM annotations WHERE project_id = ?",
            (normalized_project_id,),
        ).fetchone()["count"]

    uploaded_file = request.files.get("file")
    if uploaded_file is None or not uploaded_file.filename:
        return jsonify({"error": "No file uploaded"}), 400

    if not uploaded_file.filename.lower().endswith((".tif", ".tiff")):
        return jsonify({"error": "Only TIFF files are allowed"}), 400

    role = request.form.get("role", "main")

    if role not in ("main", "overlay"):
        return jsonify({"error": "Invalid TIFF role"}), 400

    if role == "overlay":
        return upload_overlay(
            uploaded_file,
            normalized_project_id
        )

    existing_image = bool(project["image_path"])
    if existing_image and request.form.get("replace_image") != "true":
        return jsonify(
            {
                "error": (
                    "This project already has a TIFF. Confirm replacement; "
                    "saved annotations will be cleared."
                )
            }
        ), 409

    IMAGE_STORAGE_PATH.mkdir(parents=True, exist_ok=True)
    project_folder = IMAGE_STORAGE_PATH / str(uuid.UUID(normalized_project_id))
    project_folder.mkdir(parents=True, exist_ok=True)
    image_filename = f"{uuid.uuid4()}.tif"
    stored_relative_path = f"{project_folder.name}/{image_filename}"
    persisted_path = IMAGE_STORAGE_PATH / stored_relative_path
    temporary_path = None
    metadata = None

    try:
        with tempfile.NamedTemporaryFile(
            dir=project_folder, suffix=".tif", delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        uploaded_file.save(temporary_path)
        image_data = make_image_response(
            temporary_path,
            uploaded_file.filename,
            normalized_project_id
        )
        metadata = {
            key: value
            for key, value in image_data.items()
            if key != "filename"
        }

        metadata["url"] = (
            f"/api/projects/{normalized_project_id}/image"
        )
        metadata["preview_mode"] = "rgb"
        metadata["color_table"] = None

        image_data.update(metadata)
        image_data["project_id"] = normalized_project_id
        image_data["role"] = "main"

        os.replace(temporary_path, persisted_path)
        temporary_path = None

        with get_connection() as connection:
            result = connection.execute(
                """
                UPDATE projects
                SET image_path = ?, image_filename = ?, image_metadata_json = ?
                WHERE id = ? AND user_id = ?
                """,
                (
                    stored_relative_path,
                    uploaded_file.filename,
                    json.dumps(metadata),
                    normalized_project_id,
                    session["user_id"],
                ),
            )

            if result.rowcount != 1:
                raise ValueError("Project not found or access denied")
            if existing_image:
                connection.execute(
                    "DELETE FROM annotations WHERE project_id = ?",
                    (normalized_project_id,),
                )
    except (
        OSError,
        ValueError,
        TypeError,
        sqlite3.Error,
        rasterio.errors.RasterioError,
    ) as error:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        persisted_path.unlink(missing_ok=True)
        app.logger.exception("Could not save uploaded TIFF")
        return jsonify({"error": f"Could not save TIFF: {error}"}), 400

    cleanup_warning = None
    if existing_image:
        try:
            old_path = project_image_path(
                normalized_project_id, project["image_path"]
            )
            if old_path != persisted_path:
                old_path.unlink(missing_ok=True)
        except (OSError, ValueError) as error:
            app.logger.exception("Could not remove the previous project TIFF")
            cleanup_warning = f"Previous TIFF could not be removed: {error}"

    image_data["annotations_cleared"] = bool(
        existing_image and existing_annotation_count
    )
    if cleanup_warning:
        image_data["warning"] = cleanup_warning
    return jsonify(image_data), 201


@app.route(
    "/api/previews/<project_id>/<filename>",
    methods=["GET"]
)
@login_required
def serve_preview(project_id, filename):
    """Serve a project preview image after checking project ownership."""
    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "Project not found"}), 404

    with get_connection() as connection:
        project = connection.execute(
            """
            SELECT id FROM projects
            WHERE id = ? AND user_id = ?
            """,
            (normalized_project_id, session["user_id"]),
        ).fetchone()

    if project is None:
        return jsonify({"error": "Project not found"}), 404

    preview_dir = (
        Path(__file__).resolve().parent
        / "previews"
        / normalized_project_id
    )

    response = send_from_directory(
        preview_dir,
        filename,
        mimetype="image/png"
    )

    response.headers["Cache-Control"] = "private, no-store"

    return response

@app.route(
    "/api/project-files/<project_id>/<filename>",
    methods=["GET"]
)
@login_required
def get_project_file(project_id, filename):
    """Serve an authorized project-generated or uploaded file."""
    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "Project not found"}), 404

    with get_connection() as connection:
        project = connection.execute(
            """
            SELECT id FROM projects
            WHERE id = ? AND user_id = ?
            """,
            (normalized_project_id, session["user_id"]),
        ).fetchone()

        if project is None:
            return jsonify({"error": "Project not found"}), 404

        asset = connection.execute(
            """
            SELECT id FROM project_assets
            WHERE project_id = ?
            AND (stored_name = ? OR preview_name = ?)
            """,
            (normalized_project_id, filename, filename),
        ).fetchone()

        if asset is None:
            return jsonify({"error": "Project file not found"}), 404

    project_dir = PROJECT_FILES_DIR / normalized_project_id

    response = send_from_directory(project_dir, filename)
    response.headers["Cache-Control"] = "private, no-store"

    return response

@app.route(
    "/api/projects/<project_id>/image",
    methods=["GET"]
)
@login_required
def get_main_image(project_id):
    """Serve the project's main raster with a browser-compatible content type."""
    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "Project not found"}), 404

    with get_connection() as connection:
        project = connection.execute(
            """
            SELECT image_path FROM projects
            WHERE id = ? AND user_id = ?
            """,
            (normalized_project_id, session["user_id"]),
        ).fetchone()

    if project is None or not project["image_path"]:
        return jsonify({"error": "Image not found"}), 404

    try:
        image_path = project_image_path(
            normalized_project_id,
            project["image_path"]
        )
    except ValueError:
        return jsonify({"error": "Invalid image path"}), 400

    response = send_from_directory(
        image_path.parent,
        image_path.name,
        mimetype="image/tiff"
    )

    response.headers["Cache-Control"] = "private, no-store"

    return response

@app.route("/api/edge-detection", methods=["POST"])
@login_required
def edge_detection():
    """Create a categorical edge raster from an uploaded TIFF."""
    uploaded = request.files.get("file")

    if uploaded is None or not uploaded.filename:
        return jsonify({
            "error": "No overlay TIFF was provided"
        }), 400

    if not uploaded.filename.lower().endswith((".tif", ".tiff")):
        return jsonify({
            "error": "Edge detection requires a TIFF file"
        }), 400

    with tempfile.TemporaryDirectory() as folder:
        input_path = Path(folder) / "overlay.tif"
        uploaded.save(input_path)

        try:
            with create_full_resolution_edges(input_path) as result:
                result.seek(0)
                data = result.read()

            return Response(
                data,
                mimetype="image/tiff",
                headers={
                    "Content-Disposition":
                        "inline; filename=overlay-edges.tif"
                }
            )

        except Exception as error:
            app.logger.exception("Edge detection failed")
            return jsonify({"error": str(error)}), 400

initialize_database()

if __name__ == "__main__":
    app.run(debug=True)
