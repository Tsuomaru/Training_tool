import { createEditingStyle as createLabelEditingStyle } from 'ol/style/Style.js'
import { useEffect, useRef, useImperativeHandle, forwardRef, useState, useCallback } from 'react'
import Map from 'ol/Map.js'
import View from 'ol/View.js'
import ImageLayer from 'ol/layer/Image.js'
import ImageStatic from 'ol/source/ImageStatic.js'
import VectorLayer from 'ol/layer/Vector.js'
import VectorSource from 'ol/source/Vector.js'
import Stroke from 'ol/style/Stroke.js'
import Style from 'ol/style/Style.js'
import Draw from 'ol/interaction/Draw.js'
import Select from 'ol/interaction/Select.js'
import { get as getProjection } from 'ol/proj.js'
import Projection from 'ol/proj/Projection.js'
import GeoJSON from 'ol/format/GeoJSON.js'
import 'ol/ol.css'

function createHighlightStyle(color = 'yellow', width = 20) {
  return new Style({
    stroke: new Stroke({
      color: color,
      width: width,
      lineCap: 'round',
      lineJoin: 'round'
    })
  })
}

const MapComponent = forwardRef(function MapComponent(
  { imageData, hueInverted = false, edgeDetected = false, activeTool = null,
    annotations = [], onAnnotationsChange, selectedAnnotationId,
    onSelectedAnnotationChange, selectedLabelId = null, labelClasses = [] },
  ref
) {
  const mapElement = useRef(null)
  const mapInstance = useRef(null)
  const vectorSource = useRef(null)
  const annotationLayerRef = useRef(null)
  const selectedFeatureIdRef = useRef(selectedAnnotationId)
  selectedFeatureIdRef.current = selectedAnnotationId
  const visibilityRef = useRef(new Set())
  const visibleIds = new Set()
  for (const c of labelClasses) {
    if (c.visible === false) continue
    visibleIds.add(c.id)
    for (const sub of c.subclasses || []) if (sub.visible !== false) visibleIds.add(sub.id)
  }
  visibilityRef.current = visibleIds
  const canDraw = selectedLabelId != null && visibleIds.has(selectedLabelId)
  const isVisible = feature => feature.get('labelId') == null || visibilityRef.current.has(feature.get('labelId'))
  const rasterLayerRef = useRef(null)
  const rasterExtentRef = useRef(null)
  const rasterProjectionRef = useRef(null)
  const drawInteraction = useRef(null)
  const selectInteraction = useRef(null)
  const undoStack = useRef([])
  const redoStack = useRef([])
  const annotationsChangeRef = useRef(onAnnotationsChange)
  const selectionChangeRef = useRef(onSelectedAnnotationChange)
  const [mapReady, setMapReady] = useState(false)

  annotationsChangeRef.current = onAnnotationsChange
  selectionChangeRef.current = onSelectedAnnotationChange

  const getAnnotations = useCallback((features = null) => {
    if (!mapInstance.current || !vectorSource.current) return []

    const projection = mapInstance.current.getView().getProjection()
    const collection = new GeoJSON().writeFeaturesObject(
      features || vectorSource.current.getFeatures(),
      { dataProjection: projection, featureProjection: projection }
    )
    return collection.features.map(feature => ({
      id: String(feature.id),
      labelId: feature.properties?.labelId ?? null,
      type: {
        Point: 'Point',
        LineString: 'Line',
        Polygon: 'Polygon'
      }[feature.geometry.type],
      geometry: feature.geometry,
      projection: projection.getCode()
    }))
  }, [])

  const notifyAnnotationsChanged = useCallback((features = null) => {
    annotationsChangeRef.current?.(getAnnotations(features))
  }, [getAnnotations])

  useImperativeHandle(ref, () => ({
    undo() {
      const entry = undoStack.current.pop()
      if (!entry || !vectorSource.current) return
      entry.source.removeFeature(entry.feature)
      redoStack.current.push(entry)
      if (String(entry.feature.getId()) === String(selectedAnnotationId)) {
        selectionChangeRef.current?.(null)
      }
      notifyAnnotationsChanged()
    },
    redo() {
      const entry = redoStack.current.pop()
      if (!entry || !vectorSource.current) return
      entry.source.addFeature(entry.feature)
      undoStack.current.push(entry)
      notifyAnnotationsChanged()
    },
    getZoom() {
      return mapInstance.current?.getView().getZoom() ?? null
    }
  }), [notifyAnnotationsChanged, selectedAnnotationId])

  useEffect(() => {
    if (!imageData?.preview || !mapElement.current) return undefined

    const width = Number(imageData.width) || 1
    const height = Number(imageData.height) || 1
    const projectionFromMetadata = imageData.crs
      ? getProjection(imageData.crs)
      : null

    // Use the GeoTIFF's real coordinate system when OpenLayers knows it.
    // Otherwise, use image-pixel coordinates so the raster is still viewable.
    const projection = projectionFromMetadata || new Projection({
      code: 'IMAGE_PIXELS',
      units: 'pixels',
      extent: [0, 0, width, height]
    })
    const extent = projectionFromMetadata && imageData.bounds?.length === 4
      ? imageData.bounds.map(Number)
      : [0, 0, width, height]

    const rasterSource = new ImageStatic({
      url: imageData.preview,
      imageExtent: extent,
      imageSize: [
        Number(imageData.preview_width) || Math.min(width, 1200),
        Number(imageData.preview_height) || Math.min(height, 1200)
      ],
      projection,
      interpolate: false
    })

    const rasterLayer = new ImageLayer({
      source: rasterSource,
      className: 'raster-layer'
    })
    rasterLayerRef.current = rasterLayer
    rasterExtentRef.current = extent
    rasterProjectionRef.current = projection

    // Using GeoTIFF + TileLayer to allow band manupulation
    // const source = new GeoTIFF({
    //   source: [{ url: imageData.url }],
    //   convertToRGB: 'auto',
    //   transition: 0
    // })
    // const rasterLayer = new TileLayer({ source })

    const annotations = new VectorSource()
    const annotationLayer = new VectorLayer({ source: annotations })
    const defaultStyle = annotationLayer.getStyleFunction()
    const editingStyles = createLabelEditingStyle()
    annotationLayer.setStyle((feature, resolution) => {
      if (!isVisible(feature)) return undefined
      if (selectedFeatureIdRef.current != null &&
          String(feature.getId()) === String(selectedFeatureIdRef.current)) {
        return editingStyles[feature.getGeometry().getType()] || defaultStyle(feature, resolution)
      }
      return defaultStyle(feature, resolution)
    })
    annotationLayerRef.current = annotationLayer
    vectorSource.current = annotations
    undoStack.current = []
    redoStack.current = []

    const map = new Map({
      target: mapElement.current,
      layers: [rasterLayer, annotationLayer],
      view: new View({
        projection,
        center: [(extent[0] + extent[2]) / 2, (extent[1] + extent[3]) / 2],
        extent,
        showFullExtent: true,
        zoom: 1,
        minZoom: -4,
        maxZoom: 24
      })
    })

    map.updateSize()
    const mapSize = map.getSize()
    if (mapSize) {
      map.getView().fit(extent, { size: mapSize, padding: [24, 24, 24, 24] })
    }
    mapInstance.current = map
    setMapReady(true)

    return () => {
      setMapReady(false)
      if (drawInteraction.current) {
        map.removeInteraction(drawInteraction.current)
        drawInteraction.current = null
      }
      if (selectInteraction.current) {
        map.removeInteraction(selectInteraction.current)
        selectInteraction.current = null
      }
      map.setTarget(undefined)
      mapInstance.current = null
      vectorSource.current = null
      rasterLayerRef.current = null
      rasterExtentRef.current = null
      rasterProjectionRef.current = null
    }
  }, [imageData])

  useEffect(() => {
    if (!mapReady || !vectorSource.current || !mapInstance.current) return

    const normalized = annotations.map(a => ({ id: String(a.id), labelId: a.labelId ?? null,
      type: a.type, geometry: a.geometry, projection: a.projection }))
    if (JSON.stringify(getAnnotations()) === JSON.stringify(normalized)) return

    const projection = mapInstance.current.getView().getProjection()
    const featureCollection = {
      type: 'FeatureCollection',
      features: annotations.map(annotation => ({
        type: 'Feature',
        id: annotation.id,
        properties: { labelId: annotation.labelId ?? null },
        geometry: annotation.geometry
      }))
    }
    const features = new GeoJSON().readFeatures(featureCollection, {
      dataProjection: projection,
      featureProjection: projection
    })
    vectorSource.current.clear(true)
    vectorSource.current.addFeatures(features)
    undoStack.current = []
    redoStack.current = []
  }, [annotations, getAnnotations, mapReady])

  useEffect(() => {
    const map = mapInstance.current
    if (!map || !mapReady) return undefined

    const select = new Select({
      layers: map.getLayers().getArray().filter(layer => layer.getSource() === vectorSource.current),
      filter: feature => isVisible(feature),
      style: null
    })
    select.on('select', event => {
      const feature = event.selected[0]
      selectionChangeRef.current?.(feature ? String(feature.getId()) : null)
    })
    map.addInteraction(select)
    selectInteraction.current = select

    return () => {
      map.removeInteraction(select)
      if (selectInteraction.current === select) selectInteraction.current = null
    }
  }, [mapReady])

  useEffect(() => {
    const select = selectInteraction.current
    if (!select || !vectorSource.current) return

    const selection = select.getFeatures()
    selection.clear()
    if (selectedAnnotationId === null || selectedAnnotationId === undefined) return

    const feature = vectorSource.current.getFeatureById(selectedAnnotationId)
    if (feature && isVisible(feature)) selection.push(feature)
    else if (feature) selectionChangeRef.current?.(null)
  }, [annotations, mapReady, selectedAnnotationId, labelClasses])

  useEffect(() => {
    vectorSource.current?.getFeatures().forEach(feature => feature.changed())
    annotationLayerRef.current?.changed()
    mapInstance.current?.render()
  }, [labelClasses, mapReady, selectedAnnotationId])

  useEffect(() => {
    const rasterLayer = rasterLayerRef.current
    const extent = rasterExtentRef.current
    const projection = rasterProjectionRef.current
    if (!rasterLayer || !extent || !projection || !imageData?.preview || !mapReady) return undefined

    let cancelled = false

    // Restore the original preview whenever edge detection is switched off.
    if (!edgeDetected) {
      rasterLayer.setSource(new ImageStatic({
        url: imageData.preview,
        imageExtent: extent,
        imageSize: [
          Number(imageData.preview_width) || Math.min(Number(imageData.width) || 1, 1200),
          Number(imageData.preview_height) || Math.min(Number(imageData.height) || 1, 1200)
        ],
        projection,
        interpolate: false
      }))
      return undefined
    }

    // Sobel edge detection runs on a browser canvas and only changes the preview.
    const image = new Image()
    image.onload = () => {
      if (cancelled) return
      const canvas = document.createElement('canvas')
      canvas.width = image.naturalWidth
      canvas.height = image.naturalHeight
      const context = canvas.getContext('2d', { willReadFrequently: true })
      context.drawImage(image, 0, 0)
      const source = context.getImageData(0, 0, canvas.width, canvas.height)
      const input = source.data
      const output = context.createImageData(canvas.width, canvas.height)
      const gray = new Float32Array(canvas.width * canvas.height)

      for (let i = 0, pixel = 0; i < input.length; i += 4, pixel++) {
        gray[pixel] = 0.299 * input[i] + 0.587 * input[i + 1] + 0.114 * input[i + 2]
      }

      for (let y = 1; y < canvas.height - 1; y++) {
        for (let x = 1; x < canvas.width - 1; x++) {
          const topLeft = (y - 1) * canvas.width + x - 1
          const top = topLeft + 1
          const topRight = topLeft + 2
          const left = y * canvas.width + x - 1
          const right = left + 2
          const bottomLeft = (y + 1) * canvas.width + x - 1
          const bottom = bottomLeft + 1
          const bottomRight = bottomLeft + 2

          const gx = -gray[topLeft] + gray[topRight] - 2 * gray[left] + 2 * gray[right] - gray[bottomLeft] + gray[bottomRight]
          const gy = -gray[topLeft] - 2 * gray[top] - gray[topRight] + gray[bottomLeft] + 2 * gray[bottom] + gray[bottomRight]
          const magnitude = Math.min(255, Math.hypot(gx, gy))
          const outputIndex = (y * canvas.width + x) * 4
          output.data[outputIndex] = magnitude
          output.data[outputIndex + 1] = magnitude
          output.data[outputIndex + 2] = magnitude
          output.data[outputIndex + 3] = 255
        }
      }

      if (cancelled) return
      context.putImageData(output, 0, 0)
      rasterLayer.setSource(new ImageStatic({
        url: canvas.toDataURL('image/png'),
        imageExtent: extent,
        imageSize: [canvas.width, canvas.height],
        projection,
        interpolate: false
      }))
    }
    image.onerror = () => console.error('Could not load the image preview for edge detection.')
    image.src = imageData.preview

    return () => {
      cancelled = true
      image.onload = null
      image.onerror = null
    }
  }, [edgeDetected, imageData, mapReady])

  // create the highlighter layer
  const highlightSource = useRef(new VectorSource()).current
    const highlightLayer = useRef(
      new VectorLayer({
        source: highlightSource,
        style: createHighlightStyle(),
        opacity: 0.5
      })
    ).current

  useEffect(() => {
    const map = mapInstance.current
    if (!map || !mapReady) return
    map.addLayer(highlightLayer)
    return () => map.removeLayer(highlightLayer)
  }, [highlightLayer, mapReady])

  useEffect(() => {
    const map = mapInstance.current
    if (!map || !mapReady) return undefined

    if (drawInteraction.current) {
      map.removeInteraction(drawInteraction.current)
      drawInteraction.current = null
    }

    const drawType = {
      Point: 'Point',
      Line: 'LineString',
      Polygon: 'Polygon',
      Highlighter: 'Highlighter'
    }[activeTool]

    if (!drawType || !vectorSource.current) return undefined
    if (drawType !== 'Highlighter' && !canDraw) return undefined

    const targetSource = drawType === 'Highlighter' ? highlightSource : vectorSource.current

    // use highlighter if highlighter, otherwise do normal new draw routine
    const draw = 
      drawType === 'Highlighter'
        ? new Draw({
            source: highlightSource,
            type: 'LineString',
            freehand: true,
            style: createHighlightStyle(),
            stopClick: true,
          })
        : new Draw({ source: vectorSource.current, type: drawType })
    
    if (drawType === 'Highlighter') {
      draw.getOverlay().setOpacity(0.5)
    }

    draw.on('drawend', event => {
      event.feature.setId(crypto.randomUUID())
      if (drawType !== 'Highlighter') event.feature.set('labelId', selectedLabelId)
      undoStack.current.push({ feature: event.feature, source: targetSource })
      redoStack.current = []
      if (drawType !== 'Highlighter') {
        const features = vectorSource.current.getFeatures()
        if (!features.includes(event.feature)) features.push(event.feature)
        notifyAnnotationsChanged(features)
      }
    })

    map.addInteraction(draw)
    drawInteraction.current = draw

    return () => {
      draw.abortDrawing()
      map.removeInteraction(draw)
      if (drawInteraction.current === draw) drawInteraction.current = null
    }
  }, [activeTool, highlightSource, mapReady, notifyAnnotationsChanged, selectedLabelId, canDraw])

  return (
    <div
      ref={mapElement}
      className={`openlayers-map${hueInverted && Number(imageData?.bands) >= 3 ? ' hue-inverted' : ''}${hueInverted && Number(imageData?.bands) < 3 ? ' tone-inverted' : ''}`}
      aria-label="GeoTIFF map viewport"
    />
  )
})

export default MapComponent
