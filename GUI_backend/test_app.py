import os
import sqlite3
import sys
import tempfile
import unittest
import uuid
from io import BytesIO
from pathlib import Path

import numpy as np
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

TEST_DIRECTORY = tempfile.TemporaryDirectory()
os.environ["TRAINING_TOOL_DB_PATH"] = str(Path(TEST_DIRECTORY.name) / "test.db")
os.environ["TRAINING_TOOL_IMAGE_STORAGE_PATH"] = str(
    Path(TEST_DIRECTORY.name) / "project_images"
)
sys.path.insert(0, str(Path(__file__).parent))

import app as backend


class ProjectPersistenceTests(unittest.TestCase):
    def setUp(self):
        """Create an isolated database and Flask test client."""
        self.client = backend.app.test_client()
        response = self.client.post(
            "/api/projects", json={"name": "Persistence test"}
        )
        self.assertEqual(response.status_code, 201)
        self.project_id = response.get_json()["id"]

    def test_project_state_persists_all_annotation_types_and_labels(self):
        """Verify project state round-trips points, lines, polygons, and labels."""
        state = {
            "annotations": [
                {
                    "id": "point-1",
                    "type": "Point",
                    "geometry": {"type": "Point", "coordinates": [2, 4]},
                    "projection": "EPSG:4326",
                },
                {
                    "id": "line-1",
                    "type": "Line",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[0, 0], [1, 1]],
                    },
                    "projection": "EPSG:4326",
                },
                {
                    "id": "polygon-1",
                    "type": "Polygon",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[0, 0], [0, 2], [2, 2], [0, 0]]],
                    },
                    "projection": "EPSG:4326",
                },
            ],
            "labelClasses": [
                {
                    "id": "class-1",
                    "name": "Water",
                    "visible": True,
                    "expanded": True,
                    "subclasses": [
                        {"id": "subclass-1", "name": "Lake", "visible": True}
                    ],
                }
            ],
        }

        response = self.client.put(
            f"/api/projects/{self.project_id}/state", json=state
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.get(f"/api/projects/{self.project_id}/state")
        self.assertEqual(response.status_code, 200)
        saved = response.get_json()
        self.assertEqual(saved["annotations"], state["annotations"])
        self.assertEqual(saved["labelClasses"], state["labelClasses"])

    def test_invalid_state_does_not_replace_saved_annotations(self):
        """Verify malformed project state is rejected without replacing saved data."""
        existing = {
            "annotations": [
                {
                    "id": "point-1",
                    "type": "Point",
                    "geometry": {"type": "Point", "coordinates": [2, 4]},
                    "projection": "EPSG:4326",
                }
            ],
            "labelClasses": [],
        }
        self.client.put(f"/api/projects/{self.project_id}/state", json=existing)
        invalid = {
            "annotations": [
                {
                    "id": "bad-1",
                    "type": "Point",
                    "geometry": {"type": "Polygon", "coordinates": []},
                    "projection": "EPSG:4326",
                }
            ],
            "labelClasses": [],
        }

        response = self.client.put(
            f"/api/projects/{self.project_id}/state", json=invalid
        )
        self.assertEqual(response.status_code, 400)
        saved = self.client.get(
            f"/api/projects/{self.project_id}/state"
        ).get_json()
        self.assertEqual(saved["annotations"], existing["annotations"])

    def test_upload_tiff_persists_and_can_be_loaded_again(self):
        """Verify a TIFF remains available after upload and project reload."""
        contents = self.make_tiff()
        response = self.client.post(
            "/api/upload-tiff",
            data={
                "project_id": self.project_id,
                "file": (BytesIO(contents), "map.tif"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertTrue(response.get_json()["preview"].startswith("data:image/png"))

        with backend.get_connection() as connection:
            row = connection.execute(
                "SELECT image_path FROM projects WHERE id = ?", (self.project_id,)
            ).fetchone()
        stored_image = backend.project_image_path(
            self.project_id, row["image_path"]
        )
        self.assertTrue(stored_image.is_file())

        saved = self.client.get(
            f"/api/projects/{self.project_id}/state"
        ).get_json()
        self.assertEqual(saved["image"]["filename"], "map.tif")
        self.assertTrue(saved["image"]["preview"].startswith("data:image/png"))

    def test_replacing_tiff_requires_confirmation_and_clears_old_annotations(self):
        """Verify replacing a raster requires confirmation and clears old annotations."""
        annotation_state = {
            "annotations": [
                {
                    "id": "point-1",
                    "type": "Point",
                    "geometry": {"type": "Point", "coordinates": [2, 4]},
                    "projection": "EPSG:4326",
                }
            ],
            "labelClasses": [],
        }
        self.client.put(
            f"/api/projects/{self.project_id}/state", json=annotation_state
        )
        self.upload_tiff("first.tif")

        response = self.upload_tiff("second.tif")
        self.assertEqual(response.status_code, 409)

        response = self.upload_tiff("second.tif", replace_image=True)
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertTrue(response.get_json()["annotations_cleared"])
        saved = self.client.get(
            f"/api/projects/{self.project_id}/state"
        ).get_json()
        self.assertEqual(saved["annotations"], [])
        self.assertEqual(saved["image"]["filename"], "second.tif")

    def test_existing_projects_are_migrated_without_data_loss(self):
        """Verify legacy projects receive new assets without losing state."""
        original_db_path = backend.DB_PATH
        legacy_path = Path(TEST_DIRECTORY.name) / f"legacy-{uuid.uuid4()}.db"
        project_id = str(uuid.uuid4())
        with sqlite3.connect(legacy_path) as connection:
            connection.execute(
                """
                CREATE TABLE projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    training_attempt INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                "INSERT INTO projects VALUES (?, ?, ?, ?)",
                (project_id, "Legacy project", "Training", 1),
            )

        try:
            backend.DB_PATH = legacy_path
            backend.initialize_database()
            response = self.client.get(f"/api/projects/{project_id}/state")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["annotations"], [])
            self.assertEqual(response.get_json()["labelClasses"], [])
        finally:
            backend.DB_PATH = original_db_path

    def upload_tiff(self, filename, replace_image=False):
        """Upload a generated TIFF through the API test client."""
        data = {
            "project_id": self.project_id,
            "file": (BytesIO(self.make_tiff()), filename),
        }
        if replace_image:
            data["replace_image"] = "true"
        return self.client.post(
            "/api/upload-tiff",
            data=data,
            content_type="multipart/form-data",
        )

    @staticmethod
    def make_tiff():
        """Create a small in-memory TIFF fixture."""
        with MemoryFile() as memory_file:
            with memory_file.open(
                driver="GTiff",
                width=2,
                height=2,
                count=1,
                dtype="uint8",
                transform=from_origin(0, 2, 1, 1),
            ) as dataset:
                dataset.write(np.array([[1, 2], [3, 4]], dtype=np.uint8), 1)
            return memory_file.read()


if __name__ == "__main__":
    unittest.main()
