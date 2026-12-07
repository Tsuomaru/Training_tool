
import uuid
import json

from flask import Blueprint, jsonify, request, session
from database import get_connection
from auth import login_required


projects = Blueprint("projects", __name__)


# Retrieve projects belonging to the current user
@projects.route("", methods=["GET"])
@login_required
def get_projects():
    """Return projects owned by the authenticated user."""
    user_id = session["user_id"]

    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM projects WHERE user_id = ?",
            (user_id,),
        ).fetchall()

    project_list = [
        {
            "id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "trainingAttempt": row["training_attempt"],
        }
        for row in rows
    ]

    return jsonify(project_list)


# Create a project for the current user
@projects.route("", methods=["POST"])
@login_required
def create_project():
    """Create a new project for the authenticated user."""
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Invalid request"}), 400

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
            INSERT INTO projects
                (id, name, status, training_attempt, user_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                project["id"],
                project["name"],
                project["status"],
                project["trainingAttempt"],
                session["user_id"],
            ),
        )

    return jsonify(project), 201

# Persist project visualization settings
@projects.route("/<project_id>/settings", methods=["PUT"])
@login_required
def save_project_settings(project_id):
    """Persist band selection and contrast settings for a project."""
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
            or isinstance(band_strengths[channel], bool)
            or not -100 <= band_strengths[channel] <= 100
            for channel in channels
        )
    ):
        return jsonify({"error": "Invalid band settings"}), 400

    with get_connection() as connection:
        project = connection.execute(
            """
            SELECT id FROM projects
            WHERE id = ? AND user_id = ?
            """,
            (project_id, session["user_id"]),
        ).fetchone()

        if not project:
            return jsonify({"error": "Project not found"}), 404

        connection.execute(
            """
            INSERT INTO project_settings (project_id, settings_json)
            VALUES (?, ?)
            ON CONFLICT(project_id)
            DO UPDATE SET settings_json = excluded.settings_json
            """,
            (project_id, json.dumps({
                "bandSelection": band_selection,
                "bandStrengths": band_strengths,
            })),
        )

    return jsonify({"settings": settings})

@projects.route("/<project_id>", methods=["GET"])
@login_required
def get_project(project_id):
    """Return project metadata, settings, and asset locations."""
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT * FROM projects
            WHERE id = ? AND user_id = ?
            """,
            (project_id, session["user_id"]),
        ).fetchone()

        if row is None:
            return jsonify({"error": "Project not found"}), 404

        assets = connection.execute(
            """
            SELECT * FROM project_assets
            WHERE project_id = ?
            """,
            (project_id,),
        ).fetchall()

        settings_row = connection.execute(
            """
            SELECT settings_json FROM project_settings
            WHERE project_id = ?
            """,
            (project_id,),
        ).fetchone()

    project_assets = {}

    if row["image_path"] and row["image_metadata_json"]:
        metadata = json.loads(row["image_metadata_json"])

        metadata.update({
            "filename": row["image_filename"],
            "project_id": project_id,
            "role": "main",
            "url": f"/api/projects/{project_id}/image",
        })

        project_assets["main"] = metadata

    for asset in assets:
        metadata = json.loads(asset["metadata_json"])

        metadata.update({
            "filename": asset["filename"],
            "asset_id": asset["id"],
            "preview": (
                f"/api/project-files/{project_id}/"
                f"{asset['preview_name']}"
            ),
            "url": (
                f"/api/project-files/{project_id}/"
                f"{asset['stored_name']}"
            ),
            "project_id": project_id,
            "role": asset["role"],
        })

        project_assets[asset["role"]] = metadata

    settings = (
        json.loads(settings_row["settings_json"])
        if settings_row else {}
    )

    return jsonify({
        "id": row["id"],
        "name": row["name"],
        "status": row["status"],
        "trainingAttempt": row["training_attempt"],
        "assets": project_assets,
        "settings": settings,
    })