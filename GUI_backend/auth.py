
import sqlite3
import uuid

from functools import wraps
from flask import Blueprint, jsonify, request, session
from werkzeug.security import generate_password_hash, check_password_hash
from database import get_connection


auth = Blueprint("auth", __name__)


# Registration
@auth.route("/register", methods=["POST"])
def register():
    """Create a user, set its session, and return the public profile."""
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Invalid request"}), 400

    username = data.get("username")
    password = data.get("password")

    if not isinstance(username, str) or not isinstance(password, str):
        return jsonify({"error": "Invalid credentials"}), 400

    username = username.strip()

    if not 3 <= len(username) <= 50:
        return jsonify({
            "error": "Username must contain 3-50 characters"
        }), 400

    if not 8 <= len(password) <= 128:
        return jsonify({
            "error": "Password must contain 8-128 characters"
        }), 400

    user_id = str(uuid.uuid4())
    password_hash = generate_password_hash(password)

    try:
        with get_connection() as connection:
            connection.execute(
                """
                INSERT INTO users (id, username, password_hash)
                VALUES (?, ?, ?)
                """,
                (user_id, username, password_hash),
            )
    except sqlite3.IntegrityError:
        return jsonify({
            "error": "Username already exists"
        }), 409

    session.clear()
    session["user_id"] = user_id

    return jsonify({
        "id": user_id,
        "username": username
    }), 201


# Login
@auth.route("/login", methods=["POST"])
def login():
    """Validate credentials and establish an authenticated session."""
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Invalid request"}), 400

    username = data.get("username")
    password = data.get("password")

    if not isinstance(username, str) or not isinstance(password, str):
        return jsonify({"error": "Invalid credentials"}), 400

    if len(username) > 50 or len(password) > 128:
        return jsonify({"error": "Invalid credentials"}), 401

    with get_connection() as connection:
        user = connection.execute(
            "SELECT * FROM users WHERE username = ?",
            (username.strip(),),
        ).fetchone()

    if user is None or not check_password_hash(
        user["password_hash"], password
    ):
        return jsonify({
            "error": "Invalid username or password"
        }), 401

    session.clear()
    session["user_id"] = user["id"]

    return jsonify({
        "id": user["id"],
        "username": user["username"]
    })


# Session verification
@auth.route("/session", methods=["GET"])
def check_session():
    """Return the current authenticated user's profile."""
    user_id = session.get("user_id")

    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401

    with get_connection() as connection:
        user = connection.execute(
            "SELECT id, username FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()

    if user is None:
        session.clear()
        return jsonify({"error": "User not found"}), 401

    return jsonify({
        "id": user["id"],
        "username": user["username"]
    })


# Logout
@auth.route("/logout", methods=["POST"])
def logout():
    """Clear the current authenticated session."""
    session.clear()
    return jsonify({"message": "Logged out"})


# Authentication decorator
def login_required(function):
    """Require an authenticated, existing user for a route."""
    @wraps(function)
    def wrapper(*args, **kwargs):
        """Authenticate the request before calling the decorated route."""
        user_id = session.get("user_id")

        if not user_id:
            return jsonify({
                "error": "Authentication required"
            }), 401

        with get_connection() as connection:
            user = connection.execute(
                "SELECT id FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()

        if user is None:
            session.clear()
            return jsonify({
                "error": "Authentication required"
            }), 401

        return function(*args, **kwargs)

    return wrapper
