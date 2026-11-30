from __future__ import annotations

import base64
import json
import math
import os
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import numpy as np
import rasterio
from flask import Flask, jsonify, request
from PIL import Image
from rasterio.enums import Resampling

from ImageProcessing import read_tiff

app = Flask(__name__)

DB_PATH = Path(
    os.environ.get("TRAINING_TOOL_DB_PATH", Path(__file__).parent / "projects.db")
)
IMAGE_STORAGE_PATH = Path(
    os.environ.get(
        "TRAINING_TOOL_IMAGE_STORAGE_PATH",
        Path(__file__).parent / "project_images",
    )
)
ANNOTATION_TYPES = {"Point": "Point", "Line": "LineString", "Polygon": "Polygon"}


def valid_position(position):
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


@contextmanager
def get_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database():
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                training_attempt INTEGER NOT NULL
            )
            """
        )
        project_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(projects)")
        }
        for column, definition in (
            ("image_path", "TEXT"),
            ("image_filename", "TEXT"),
            ("image_metadata_json", "TEXT"),
        ):
            if column not in project_columns:
                connection.execute(f"ALTER TABLE projects ADD COLUMN {column} {definition}")

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS annotations (
                id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                annotation_type TEXT NOT NULL
                    CHECK (annotation_type IN ('Point', 'Line', 'Polygon')),
                geometry_json TEXT NOT NULL,
                projection TEXT NOT NULL,
                PRIMARY KEY (project_id, id),
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS project_labels (
                project_id TEXT PRIMARY KEY,
                label_classes_json TEXT NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
            """
        )


def make_image_response(file_path: Path, filename: str) -> dict:
    info = read_tiff(file_path)
    with rasterio.open(file_path) as image:
        scale = min(1200 / image.width, 1200 / image.height, 1)
        preview_width = max(1, int(image.width * scale))
        preview_height = max(1, int(image.height * scale))
        band_indexes = list(range(1, min(image.count, 3) + 1))
        pixels = image.read(
            indexes=band_indexes,
            out_shape=(len(band_indexes), preview_height, preview_width),
            resampling=Resampling.bilinear,
        )

        channels = []
        for band in pixels:
            low, high = np.percentile(band, [2, 98])
            if high > low:
                band = np.clip((band - low) / (high - low) * 255, 0, 255)
            else:
                band = np.zeros_like(band)
            channels.append(band.astype(np.uint8))

        if len(channels) == 1:
            preview = Image.fromarray(channels[0], mode="L")
        else:
            while len(channels) < 3:
                channels.append(channels[-1])
            preview = Image.fromarray(np.stack(channels, axis=-1), mode="RGB")

        buffer = BytesIO()
        preview.save(buffer, format="PNG")

    encoded = base64.b64encode(buffer.getvalue()).decode("utf-8")
    return {
        "filename": filename,
        **info,
        "preview": "data:image/png;base64," + encoded,
        "preview_width": preview_width,
        "preview_height": preview_height,
    }


def project_image_path(project_id: str, stored_path: str) -> Path:
    project_folder = (IMAGE_STORAGE_PATH / str(uuid.UUID(project_id))).resolve()
    image_path = (IMAGE_STORAGE_PATH / stored_path).resolve()
    if image_path.parent != project_folder:
        raise ValueError("Invalid stored image path")
    return image_path


def validate_annotations(value):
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
            (annotation_id, annotation_type, geometry_json, projection)
        )
    return normalized


def validate_label_classes(value):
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
    return "Training Tool Backend is running!"


@app.route("/api/test")
def test():
    return {"message": "Connected to Flask!"}


@app.route("/api/projects", methods=["GET"])
def get_projects():
    with get_connection() as connection:
        rows = connection.execute("SELECT * FROM projects").fetchall()

    projects = [
        {
            "id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "trainingAttempt": row["training_attempt"],
        }
        for row in rows
    ]
    return jsonify(projects)


@app.route("/api/projects", methods=["POST"])
def create_project():
    data = request.get_json(silent=True) or {}
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return jsonify({"error": "Project name is required"}), 400

    project = {
        "id": str(uuid.uuid4()),
        "name": name.strip(),
        "status": "Training",
        "trainingAttempt": 1,
    }
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO projects (id, name, status, training_attempt)
            VALUES (?, ?, ?, ?)
            """,
            (
                project["id"],
                project["name"],
                project["status"],
                project["trainingAttempt"],
            ),
        )
    return jsonify(project), 201


@app.route("/api/projects/<project_id>/state", methods=["GET", "PUT"])
def project_state(project_id):
    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "Project not found"}), 404

    with get_connection() as connection:
        project = connection.execute(
            "SELECT * FROM projects WHERE id = ?", (normalized_project_id,)
        ).fetchone()
        if project is None:
            return jsonify({"error": "Project not found"}), 404

        if request.method == "PUT":
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify({"error": "A JSON project state is required"}), 400
            try:
                annotations = validate_annotations(data.get("annotations"))
                label_classes_json = validate_label_classes(data.get("labelClasses"))
            except ValueError as error:
                return jsonify({"error": str(error)}), 400

            connection.execute(
                "DELETE FROM annotations WHERE project_id = ?",
                (normalized_project_id,),
            )
            connection.executemany(
                """
                INSERT INTO annotations
                    (id, project_id, annotation_type, geometry_json, projection)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        annotation_id,
                        normalized_project_id,
                        annotation_type,
                        geometry_json,
                        projection,
                    )
                    for annotation_id, annotation_type, geometry_json, projection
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
            SELECT id, annotation_type, geometry_json, projection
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
            image = make_image_response(image_path, project["image_filename"])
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
                }
                for row in annotations
            ],
            "labelClasses": label_classes,
        }
    )


@app.route("/api/upload-tiff", methods=["POST"])
def upload_tiff():
    project_id = request.form.get("project_id", "")
    try:
        normalized_project_id = str(uuid.UUID(project_id))
    except ValueError:
        return jsonify({"error": "A valid project_id is required"}), 400

    with get_connection() as connection:
        project = connection.execute(
            "SELECT * FROM projects WHERE id = ?", (normalized_project_id,)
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
        image_data = make_image_response(temporary_path, uploaded_file.filename)
        metadata = {
            key: value
            for key, value in image_data.items()
            if key not in {"filename", "preview", "preview_width", "preview_height"}
        }
        os.replace(temporary_path, persisted_path)
        temporary_path = None

        with get_connection() as connection:
            connection.execute(
                """
                UPDATE projects
                SET image_path = ?, image_filename = ?, image_metadata_json = ?
                WHERE id = ?
                """,
                (
                    stored_relative_path,
                    uploaded_file.filename,
                    json.dumps(metadata),
                    normalized_project_id,
                ),
            )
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


initialize_database()

if __name__ == "__main__":
    app.run(debug=True)
