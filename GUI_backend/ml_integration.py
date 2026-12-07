import numpy as np
import rasterio

from pathlib import Path
from rasterio.features import rasterize
from rasterio.transform import Affine

from pixel_pipeline import run_pipeline, TrainingConfig
from pixel_pipeline.extraction import densify_polygon
from predict_image import predict_image

def geometry_to_pixels(geometry, width, height):
    """Rasterize a point, line, or polygon annotation into valid pixel coordinates."""
    geometry_type = geometry["type"]
    coordinates = geometry["coordinates"]

    if geometry_type == "Point":

        x, y = np.floor(coordinates).astype(int)
        pixels = np.array([[x, y]])

    elif geometry_type == "Polygon":

        if len(coordinates) == 1:
            pixels = densify_polygon(
                np.asarray(coordinates[0], dtype=float),
                shape=(height, width)
            )
        else:
            # Preserve interior holes in polygons.
            mask = rasterize(
                [(geometry, 1)],
                out_shape=(height, width),
                transform=Affine.identity(),
                fill=0,
                dtype="uint8"
            )

            rows, cols = np.nonzero(mask)
            pixels = np.column_stack((cols, rows))

    elif geometry_type == "LineString":

        mask = rasterize(
            [(geometry, 1)],
            out_shape=(height, width),
            transform=Affine.identity(),
            fill=0,
            dtype="uint8"
        )

        rows, cols = np.nonzero(mask)
        pixels = np.column_stack((cols, rows))

    else:
        raise ValueError(
            f"Unsupported geometry type: {geometry_type}"
        )

    valid = (
        (pixels[:, 0] >= 0)
        & (pixels[:, 0] < width)
        & (pixels[:, 1] >= 0)
        & (pixels[:, 1] < height)
    )

    return pixels[valid]

def build_training_records(
    image_id,
    annotations,
    label_id_map,
    width,
    height
):
    """Expand labeled annotations into pixel-level ML training records."""
    records = []

    for annotation in annotations:

        label_id = annotation["labelId"]

        if label_id not in label_id_map:
            raise ValueError(
                f"Unknown label ID: {label_id}"
            )

        ml_label = label_id_map[label_id]

        pixels = geometry_to_pixels(
            annotation["geometry"],
            width,
            height
        )

        for i, (x, y) in enumerate(pixels):

            pixel_id = f"{annotation['id']}_{i}"

            records.append((
                image_id,
                pixel_id,
                (int(x), int(y)),
                ml_label
            ))

    if not records:
        raise ValueError("No valid training pixels found")

    return records
def build_label_mapping(label_classes, annotations):
    """Map project label IDs to stable numeric classes used by the model."""
    label_id_map = {}
    label_map = {}

    used_labels = {
        annotation["labelId"]
        for annotation in annotations
    }

    def register_label(label_id, name):
        """Register an annotation label if it is present in the training set."""
        if label_id not in used_labels:
            return

        ml_id = len(label_map) + 1

        if ml_id > 255:
            raise ValueError("Maximum of 255 ML classes supported")

        label_id_map[label_id] = ml_id
        label_map[ml_id] = name

    for label_class in label_classes:

        register_label(
            label_class["id"],
            label_class["name"]
        )

        for subclass in label_class.get("subclasses", []):

            register_label(
                subclass["id"],
                f"{label_class['name']} / {subclass['name']}"
            )

    unknown_labels = used_labels - set(label_id_map)

    if unknown_labels:
        raise ValueError(
            f"Unknown annotation labels: {unknown_labels}"
        )

    if len(label_map) < 2:
        raise ValueError(
            "At least two annotated classes are required for training"
        )

    return label_id_map, label_map

def get_band_configuration(image_path, use_nir=False):
    """Resolve raster band indexes and derived feature names for training."""

    with rasterio.open(image_path) as image:
        band_count = image.count

    if band_count < 3:
        raise ValueError(
            "The ML pipeline requires at least three RGB bands"
        )

    band_map = {
        "R": 1,
        "G": 2,
        "B": 3
    }

    features = ["R", "G", "B", "grayscale"]

    if use_nir:
        if band_count < 4:
            raise ValueError("Image does not have a fourth band")

        band_map["NIR"] = 4
        features = ["R", "G", "B", "NIR", "NDVI"]

    return band_map, features

def train_project(
    project_id,
    image_path,
    annotations,
    label_classes,
    output_dir,
    use_nir=False
):
    """Convert project annotations into samples, train the RF model, and evaluate it."""
    output_dir = Path(output_dir)

    training_dir = output_dir / "training"

    output_dir.mkdir(parents=True, exist_ok=True)

    with rasterio.open(image_path) as image:
        width = image.width
        height = image.height

    # Map UUIDs to ML class IDs
    label_id_map, label_map = build_label_mapping(
        label_classes,
        annotations
    )

    # Convert annotations into training records
    records = build_training_records(
        project_id,
        annotations,
        label_id_map,
        width,
        height
    )

    # Configure spectral features
    band_map, features = get_band_configuration(
        image_path,
        use_nir=use_nir
    )

    config = TrainingConfig(
        features=features,
        max_per_class=20000
    )

    # Train the model
    result = run_pipeline(
        records,
        {project_id: image_path},
        label_map=label_map,
        coord_system="pixel",
        band_map=band_map,
        config=config,
        output_dir=training_dir,
        split="spatial_block",
        make_plots=False
    )

   

    return {
        "training": result,
        "label_id_map": label_id_map,
        "label_map": label_map
    }

def apply_project_model(
    image_path,
    attempt_dir,
    use_nir=False
):
    """Load a saved project model and predict a class raster and metrics."""
    attempt_dir = Path(attempt_dir)

    model_path = attempt_dir / "training" / "model.joblib"
    prediction_dir = attempt_dir / "prediction"

    if not model_path.is_file():
        raise ValueError("Trained model not found")

    band_map, _ = get_band_configuration(
        image_path,
        use_nir=use_nir
    )

    result = predict_image(
        model_path=model_path,
        image_path=image_path,
        output_dir=prediction_dir,
        band_map=band_map,
        tile_size=1024,
        write_confidence=False,
        make_preview=False,
        write_pixel_table=False
    )

    return result