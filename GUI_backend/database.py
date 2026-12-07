
import os
import sqlite3
from pathlib import Path
from contextlib import contextmanager


DB_PATH = Path(
    os.environ.get(
        "TRAINING_TOOL_DB_PATH",
        Path(__file__).parent / "projects.db"
    )
)


@contextmanager
def get_connection():
    """Open a configured SQLite connection with commit and rollback handling."""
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
    """Create all application tables and migrate existing database state."""
    with get_connection() as connection:

        # Users table
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        # Projects table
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

        # Project schema migration
        project_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(projects)"
            )
        }

        for column, definition in (
            ("image_path", "TEXT"),
            ("image_filename", "TEXT"),
            ("image_metadata_json", "TEXT"),
            ("user_id", "TEXT REFERENCES users(id)"),
        ):
            if column not in project_columns:
                connection.execute(
                    f"ALTER TABLE projects ADD COLUMN {column} {definition}"
                )

        # Index for retrieving user-owned projects
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_projects_user_id
            ON projects(user_id)
            """
        )

        # Annotations table
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS annotations (
                id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                annotation_type TEXT NOT NULL
                    CHECK (
                        annotation_type IN ('Point', 'Line', 'Polygon')
                    ),
                geometry_json TEXT NOT NULL,
                projection TEXT NOT NULL,
                label_id TEXT,
                PRIMARY KEY (project_id, id),
                FOREIGN KEY (project_id)
                    REFERENCES projects(id) ON DELETE CASCADE
            )
            """
        )

        # Annotation schema migration
        annotation_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(annotations)"
            )
        }

        if "label_id" not in annotation_columns:
            connection.execute(
                "ALTER TABLE annotations ADD COLUMN label_id TEXT"
            )

        # Project labels table
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS project_labels (
                project_id TEXT PRIMARY KEY,
                label_classes_json TEXT NOT NULL,
                FOREIGN KEY (project_id)
                    REFERENCES projects(id) ON DELETE CASCADE
            )
            """
        )

                # Project image and overlay assets
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS project_assets (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                role TEXT NOT NULL,
                filename TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                preview_name TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                FOREIGN KEY(project_id)
                    REFERENCES projects(id) ON DELETE CASCADE,
                UNIQUE(project_id, role)
            )
            """
        )

        # Project visualization and display settings
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS project_settings (
                project_id TEXT PRIMARY KEY,
                settings_json TEXT NOT NULL,
                FOREIGN KEY(project_id)
                    REFERENCES projects(id) ON DELETE CASCADE
            )
            """
        )

                # Project assets
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS project_assets (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                role TEXT NOT NULL,
                filename TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                preview_name TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                FOREIGN KEY(project_id)
                    REFERENCES projects(id) ON DELETE CASCADE,
                UNIQUE(project_id, role)
            )
            """
        )

        # Project visualization settings
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS project_settings (
                project_id TEXT PRIMARY KEY,
                settings_json TEXT NOT NULL,
                FOREIGN KEY(project_id)
                    REFERENCES projects(id) ON DELETE CASCADE
            )
            """
        )
