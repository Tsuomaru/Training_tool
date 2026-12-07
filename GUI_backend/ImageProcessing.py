
import rasterio
import numpy as np


def read_tiff(file_path):
    """Read TIFF metadata and calculate approximate per-band statistics."""
    with rasterio.open(file_path) as image:
        sample_height = min(image.height, 512)
        sample_width = min(image.width, 512)

        result = {
            "width": image.width,
            "height": image.height,
            "bands": image.count,
            "band_names": [
                f"{image.tags(i + 1).get('name', f'Band {i + 1}')}: {image.colorinterp[i].name}"
                for i in range(image.count)
            ],
            "min": [],
            "max": [],
            "mean": [],
            "std": [],
            "data_type": image.dtypes,
            "crs": str(image.crs),
            "resolution": image.res,
            "bounds": [
                image.bounds.left,
                image.bounds.bottom,
                image.bounds.right,
                image.bounds.top
            ],
            "transform": list(image.transform)[:6]
        }

        for band_index in range(1, image.count + 1):
            sample = image.read(
                band_index,
                out_shape=(sample_height, sample_width),
                resampling=rasterio.enums.Resampling.nearest,
                masked=True
            )

            values = np.asarray(
                sample.compressed(),
                dtype=np.float64
            )
            values = values[np.isfinite(values)]

            if values.size:
                result["min"].append(float(values.min()))
                result["max"].append(float(values.max()))
                result["mean"].append(float(values.mean()))
                result["std"].append(float(values.std()))
            else:
                result["min"].append(0.0)
                result["max"].append(0.0)
                result["mean"].append(0.0)
                result["std"].append(0.0)

        return result


def convert_annotation_to_pixels(file_path, geometry, projection):
    """Convert annotation coordinates into raster pixel coordinates."""
    with rasterio.open(file_path) as image:

        if projection != "IMAGE_PIXELS":
            if image.crs is None:
                raise ValueError("Image has no CRS")

            if rasterio.crs.CRS.from_user_input(projection) != image.crs:
                raise ValueError("Annotation CRS does not match image CRS")

            if image.transform.b != 0 or image.transform.d != 0:
                raise ValueError("Rotated or sheared raster is not supported")

        def convert_coordinates(coords):
            """Recursively convert a coordinate array from map or image coordinates."""
            if isinstance(coords[0], (int, float)):
                x, y = coords[:2]

                if projection == "IMAGE_PIXELS":
                    pixel_x = x
                    pixel_y = image.height - y
                else:
                    pixel_x, pixel_y = ~image.transform * (x, y)

                return [float(pixel_x), float(pixel_y)]

            return [
                convert_coordinates(coord)
                for coord in coords
            ]

        return {
            "type": geometry["type"],
            "coordinates": convert_coordinates(
                geometry["coordinates"]
            )
        }
