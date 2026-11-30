import rasterio

def read_tiff(file_path):
    with rasterio.open(file_path) as image:
        return {
            "width": image.width,
            "height": image.height,
            "bands": image.count,
            "band_names": [image.tags(i + 1).get("name", f"Band {i + 1}") for i in range(image.count)],
            "data_type": image.dtypes,
            "crs": str(image.crs),
            "resolution": image.res,
            "bounds": [image.bounds.left, image.bounds.bottom, image.bounds.right, image.bounds.top],
            "transform": list(image.transform)[:6]
        }

def convert_annotation_to_pixels(file_path, geometry, projection):
    with rasterio.open(file_path) as image:

        if projection != "IMAGE_PIXELS":
            if image.crs is None:
                raise ValueError("Image has no CRS")

            if rasterio.crs.CRS.from_user_input(projection) != image.crs:
                raise ValueError("Annotation CRS does not match image CRS")

            if image.transform.b != 0 or image.transform.d != 0:
                raise ValueError("Rotated or sheared raster is not supported")

        def convert_coordinates(coords):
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