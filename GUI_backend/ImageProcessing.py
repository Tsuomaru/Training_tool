import rasterio
import numpy as np


# Read TIFF metadata and calculate approximate per-band statistics from a sample.
def read_tiff(file_path):
    """Read TIFF metadata and calculate approximate stats from a small sample."""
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
            "bounds": [image.bounds.left, image.bounds.bottom, image.bounds.right, image.bounds.top]
        }

        for band_index in range(1, image.count + 1):
            sample = image.read(
                band_index,
                out_shape=(sample_height, sample_width),
                resampling=rasterio.enums.Resampling.nearest,
                masked=True
            )
            values = np.asarray(sample.compressed(), dtype=np.float64)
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
