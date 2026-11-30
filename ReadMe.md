# Run Guide

python -m pip install Flask Pillow rasterio numpy

cd Training_tool/GUI_backend

python app.py

(OPEN NEW TERMINAL) 

cd Training_tool/GUI_Training

npm install

npm run dev

Projects, label classes, and point/line/polygon annotations are saved automatically in
`GUI_backend/projects.db`. Uploaded TIFF files are stored under
`GUI_backend/project_images/`; keep that folder alongside the database to retain project
images. Replacing a project's TIFF clears its annotations because they belong to the
previous image.
