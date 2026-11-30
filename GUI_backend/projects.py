
import uuid

from flask import Blueprint, jsonify, request, session
from database import get_connection
from auth import login_required


projects = Blueprint("projects", __name__)


# Retrieve projects belonging to the current user
@projects.route("", methods=["GET"])
@login_required
def get_projects():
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
