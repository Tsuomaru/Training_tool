# Run Guide

## Start the app locally

Install Python 3 and Node.js (which includes npm), then run this from the repository root:

```bash
# Windows
py -3 start_local.py

# macOS / Linux
python3 start_local.py
```

On the first run, the script creates a `.venv`, installs the backend Python and frontend npm dependencies, generates a Flask secret key, and starts both the backend and Vite development server. Open the frontend URL printed by Vite. Press Ctrl+C to stop both services.

The script can be run again to start the app; dependency installation is repeated to keep the environment up to date.

Projects, label classes, and point/line/polygon annotations are saved automatically in
`GUI_backend/projects.db`. Uploaded TIFF files are stored under
`GUI_backend/project_images/`; keep that folder alongside the database to retain project
images. Replacing a project's TIFF clears its annotations because they belong to the
previous image.
