
from flask import Flask, request, jsonify, send_from_directory
import sqlite3
import uuid
from pathlib import Path
from PIL import Image, UnidentifiedImageError
from io import BytesIO
import base64
from ImageProcessing import read_tiff 
import os 
import tempfile
import rasterio
from rasterio.enums import Resampling
import numpy as np
import json
import shutil

app = Flask(__name__)

# Store the database inside GUI_backend
DB_PATH = Path(__file__).parent / "projects.db"
PROJECT_FILES_DIR = Path(__file__).parent / "project_files"


def get_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection

@app.route("/api/upload-tiff", methods=["POST"])
def upload_tiff():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    file = request.files["file"]
    project_id = request.form.get("project_id")
    role = request.form.get("role", "main")

    if not file.filename.lower().endswith((".tif", ".tiff")):
        return jsonify({"error": "Only TIFF files are allowed"}), 400
    if role not in ("main", "overlay"):
        return jsonify({"error": "Invalid TIFF role"}), 400

    with tempfile.TemporaryDirectory() as folder:
        file_path = os.path.join(folder, "uploaded.tif")
        file.save(file_path)

        try:
            # Read TIFF metadata using Rasterio
            info = read_tiff(file_path)

            # Generate image preview using rasterio
            with rasterio.open(file_path) as image:
                scale = min(1200 / image.width, 1200 / image.height, 1)

                preview_width = max(1, int(image.width * scale))
                preview_height = max(1, int(image.height * scale))

                band_indexes = list(range(1, min(image.count, 3) + 1))

                pixels = image.read(
                    indexes=band_indexes,
                    out_shape=(len(band_indexes), preview_height, preview_width),
                    resampling=Resampling.bilinear
                )

                # Convert pixel values to a displayable 8-bit range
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

                    preview = Image.fromarray(
                        np.stack(channels, axis=-1),
                        mode="RGB"
                    )

                buffer = BytesIO()
                preview.save(buffer, format="PNG")

            encoded = base64.b64encode(buffer.getvalue()).decode("utf-8")
            result = {
                "filename": file.filename,
                **info,
                "preview": "data:image/png;base64," + encoded,
                "preview_width": preview_width,
                "preview_height": preview_height
            }

            if project_id:
                with get_connection() as connection:
                    project = connection.execute(
                        "SELECT id FROM projects WHERE id = ?", (project_id,)
                    ).fetchone()
                if not project:
                    return jsonify({"error": "Project not found"}), 404

                project_dir = PROJECT_FILES_DIR / project_id
                project_dir.mkdir(parents=True, exist_ok=True)
                asset_id = str(uuid.uuid4())
                stored_name = f"{asset_id}.tif"
                preview_name = f"{asset_id}.png"
                tif_path = project_dir / stored_name
                preview_path = project_dir / preview_name

                shutil.copyfile(file_path, tif_path)
                with open(preview_path, "wb") as destination:
                    preview.save(destination, format="PNG")

                with get_connection() as connection:
                    old_asset = connection.execute(
                        "SELECT stored_name, preview_name FROM project_assets WHERE project_id = ? AND role = ?",
                        (project_id, role),
                    ).fetchone()
                    connection.execute(
                        "DELETE FROM project_assets WHERE project_id = ? AND role = ?",
                        (project_id, role),
                    )
                    connection.execute(
                        """
                        INSERT INTO project_assets
                            (id, project_id, role, filename, stored_name, preview_name, metadata_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            asset_id,
                            project_id,
                            role,
                            file.filename,
                            stored_name,
                            preview_name,
                            json.dumps(result),
                        ),
                    )

                if old_asset:
                    for name in (old_asset["stored_name"], old_asset["preview_name"]):
                        old_path = project_dir / name
                        if old_path.exists():
                            old_path.unlink()

                result.update({
                    "asset_id": asset_id,
                    "preview": f"/api/project-files/{project_id}/{preview_name}",
                    "url": f"/api/project-files/{project_id}/{stored_name}",
                    "project_id": project_id,
                    "role": role,
                })

            return jsonify(result)

        except Exception as error:
            return jsonify({"error": str(error)}), 400

def initialize_database():
    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                training_attempt INTEGER NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS project_assets (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                role TEXT NOT NULL,
                filename TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                preview_name TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
                UNIQUE(project_id, role)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS project_settings (
                project_id TEXT PRIMARY KEY,
                settings_json TEXT NOT NULL,
                FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        """)


@app.route("/")
def home():
    return "Training Tool Backend is running!"


@app.route("/api/test")
def test():
    return {"message": "Connected to Flask!"}


# Retrieve saved projects
@app.route("/api/projects", methods=["GET"])
def get_projects():
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM projects"
        ).fetchall()

        projects = []
        for row in rows:
            asset = connection.execute(
                """
                SELECT id, stored_name, preview_name
                FROM project_assets
                WHERE project_id = ? AND role = 'main'
                """,
                (row["id"],),
            ).fetchone()
            projects.append({
                "id": row["id"],
                "name": row["name"],
                "status": row["status"],
                "trainingAttempt": row["training_attempt"],
                "preview": (
                    f"/api/project-files/{row['id']}/{asset['preview_name']}"
                    if asset else None
                )
            })

    return jsonify(projects)


@app.route("/api/projects/<project_id>", methods=["GET"])
def get_project(project_id):
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if not row:
            return jsonify({"error": "Project not found"}), 404

        assets = connection.execute(
            """
            SELECT id, role, filename, stored_name, preview_name, metadata_json
            FROM project_assets
            WHERE project_id = ?
            """,
            (project_id,),
        ).fetchall()
        settings_row = connection.execute(
            "SELECT settings_json FROM project_settings WHERE project_id = ?",
            (project_id,),
        ).fetchone()

    project_assets = {}
    for asset in assets:
        metadata = json.loads(asset["metadata_json"])
        metadata.update({
            "filename": asset["filename"],
            "asset_id": asset["id"],
            "preview": f"/api/project-files/{project_id}/{asset['preview_name']}",
            "url": f"/api/project-files/{project_id}/{asset['stored_name']}",
            "project_id": project_id,
            "role": asset["role"],
        })
        project_assets[asset["role"]] = metadata
    settings = json.loads(settings_row["settings_json"]) if settings_row else {}

    return jsonify({
        "id": row["id"],
        "name": row["name"],
        "status": row["status"],
        "trainingAttempt": row["training_attempt"],
        "assets": project_assets,
        "settings": settings,
    })


@app.route("/api/projects/<project_id>/settings", methods=["PUT"])
def save_project_settings(project_id):
    settings = request.get_json(silent=True)
    if not isinstance(settings, dict):
        return jsonify({"error": "Project settings must be an object"}), 400

    band_selection = settings.get("bandSelection")
    band_strengths = settings.get("bandStrengths")
    channels = ("r", "g", "b")
    if (
        not isinstance(band_selection, dict)
        or not isinstance(band_strengths, dict)
        or any(
            not isinstance(band_selection.get(channel), int)
            or isinstance(band_selection.get(channel), bool)
            or band_selection[channel] < 1
            for channel in channels
        )
        or any(
            not isinstance(band_strengths.get(channel), (int, float))
            or isinstance(band_strengths.get(channel), bool)
            or not 0 <= band_strengths[channel] <= 100
            for channel in channels
        )
    ):
        return jsonify({"error": "Invalid band settings"}), 400

    with get_connection() as connection:
        project = connection.execute(
            "SELECT id FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if not project:
            return jsonify({"error": "Project not found"}), 404

        connection.execute(
            """
            INSERT INTO project_settings (project_id, settings_json)
            VALUES (?, ?)
            ON CONFLICT(project_id) DO UPDATE SET settings_json = excluded.settings_json
            """,
            (project_id, json.dumps({
                "bandSelection": band_selection,
                "bandStrengths": band_strengths,
            })),
        )

    return jsonify({"settings": settings})


@app.route("/api/project-files/<project_id>/<filename>", methods=["GET"])
def get_project_file(project_id, filename):
    project_dir = PROJECT_FILES_DIR / project_id
    if not project_dir.is_dir():
        return jsonify({"error": "Project file not found"}), 404
    return send_from_directory(project_dir, filename)


# Create and save a project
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
        "trainingAttempt": 1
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
                project["trainingAttempt"]
            )
        )

    return jsonify(project), 201

initialize_database()

if __name__ == "__main__":
    app.run(debug=True)
