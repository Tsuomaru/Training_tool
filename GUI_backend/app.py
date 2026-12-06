from flask import Flask, request, jsonify, Response, send_from_directory
import sqlite3
import uuid
from pathlib import Path
from io import BytesIO
import base64
import json
import os
import shutil
import tempfile

from PIL import Image
import rasterio
from rasterio.enums import Resampling
from rasterio.io import MemoryFile
from rasterio.windows import Window
import numpy as np

from ImageProcessing import read_tiff

# Flask application and on-disk locations for project records and uploaded assets.
app = Flask(__name__)

DB_PATH = Path(__file__).parent / "projects.db"
PROJECT_FILES_DIR = Path(__file__).parent / "project_files"


# Open a SQLite connection that returns rows accessible by column name.
def get_connection():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


# Create a smaller browser preview while preserving palette colors and transparency.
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






# Generate class-boundary pixels from the original TIFF using bounded-memory tiles.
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



@app.route("/api/upload-tiff", methods=["POST"])
# Receive a TIFF, calculate metadata, create a preview, and persist project assets.
def upload_tiff():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    uploaded = request.files["file"]
    project_id = request.form.get("project_id")
    role = request.form.get("role", "main")

    if not uploaded.filename.lower().endswith((".tif", ".tiff")):
        return jsonify({"error": "Only TIFF files are allowed"}), 400
    if role not in ("main", "overlay"):
        return jsonify({"error": "Invalid TIFF role"}), 400

    with tempfile.TemporaryDirectory() as folder:
        file_path = os.path.join(folder, "uploaded.tif")
        uploaded.save(file_path)

        try:
            info = read_tiff(file_path)
            with rasterio.open(file_path) as image:
                preview, preview_width, preview_height, preview_mode = make_preview(image)
                color_table = None
                if preview_mode == "palette":
                    color_table = {
                        str(value): list(color)
                        for value, color in image.colormap(1).items()
                    }

            preview_buffer = BytesIO()
            preview.save(preview_buffer, format="PNG")
            preview_bytes = preview_buffer.getvalue()
            encoded = base64.b64encode(preview_bytes).decode("utf-8")

            result = {
                "filename": uploaded.filename,
                **info,
                "preview": "data:image/png;base64," + encoded,
                "preview_width": preview_width,
                "preview_height": preview_height,
                "preview_mode": preview_mode,
                "color_table": color_table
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
                preview_path.write_bytes(preview_bytes)

                # Do not store the base64 preview in SQLite; the image is stored separately.
                metadata = {key: value for key, value in result.items() if key != "preview"}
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
                            asset_id, project_id, role, uploaded.filename,
                            stored_name, preview_name, json.dumps(metadata)
                        ),
                    )

                if old_asset:
                    for old_name in (old_asset["stored_name"], old_asset["preview_name"]):
                        old_path = project_dir / old_name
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
            app.logger.exception("TIFF upload/preview failed")
            return jsonify({"error": str(error)}), 400


@app.route("/api/edge-detection", methods=["POST"])
# Run full-resolution edge processing on an uploaded overlay and return a TIFF response.
def edge_detection():
    if "file" not in request.files:
        return jsonify({"error": "No overlay TIFF was provided"}), 400

    uploaded = request.files["file"]
    if not uploaded.filename.lower().endswith((".tif", ".tiff")):
        return jsonify({"error": "Edge detection requires a TIFF file"}), 400

    with tempfile.TemporaryDirectory() as folder:
        input_path = os.path.join(folder, "overlay.tif")
        uploaded.save(input_path)
        try:
            result = create_full_resolution_edges(input_path)
            data = result.read()
            result.close()
            return Response(
                data,
                mimetype="image/tiff",
                headers={"Content-Disposition": "inline; filename=overlay-edges.tif"}
            )
        except Exception as error:
            app.logger.exception("Full-resolution edge detection failed")
            return jsonify({"error": str(error)}), 400


# Create the project, saved-asset, and project-settings tables when missing.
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
# Simple health message for requests to the backend root URL.
def home():
    return "Training Tool Backend is running!"


@app.route("/api/test")
# Lightweight endpoint used to confirm frontend-to-backend communication.
def test():
    return {"message": "Connected to Flask!"}


@app.route("/api/projects", methods=["GET"])
# Return the project organizer list, including each main image preview when available.
def get_projects():
    with get_connection() as connection:
        rows = connection.execute("SELECT * FROM projects").fetchall()
        projects = []
        for row in rows:
            asset = connection.execute(
                """
                SELECT preview_name FROM project_assets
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
# Return one project together with saved TIFF metadata and display settings.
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
            FROM project_assets WHERE project_id = ?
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
# Validate and persist the selected RGB bands and intensity settings.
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
            or isinstance(band_selection[channel], bool)
            or band_selection[channel] < 1
            for channel in channels
        )
        or any(
            not isinstance(band_strengths.get(channel), (int, float))
            or isinstance(band_strengths.get(channel), bool)
            or not -100 <= band_strengths[channel] <= 100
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
# Serve a TIFF or preview file saved inside the requested project folder.
def get_project_file(project_id, filename):
    project_dir = PROJECT_FILES_DIR / project_id
    if not project_dir.is_dir():
        return jsonify({"error": "Project file not found"}), 404
    return send_from_directory(project_dir, filename)


@app.route("/api/projects", methods=["POST"])
# Validate a project name and insert a new project record into SQLite.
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
            (project["id"], project["name"], project["status"], project["trainingAttempt"])
        )
    return jsonify(project), 201


# Ensure the database tables exist before Flask starts serving requests.
initialize_database()

if __name__ == "__main__":
    app.run(debug=True)
