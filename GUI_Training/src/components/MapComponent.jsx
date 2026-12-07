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
import PointerInteraction from 'ol/interaction/Pointer.js'
import { get as getProjection } from 'ol/proj.js'
import Projection from 'ol/proj/Projection.js'
import GeoJSON from 'ol/format/GeoJSON.js'
import TileLayer from 'ol/layer/WebGLTile.js'
import GeoTIFF from 'ol/source/GeoTIFF.js'
import 'ol/ol.css'

const DEFAULT_HIGHLIGHT_SIZE = 20

function createHighlightStyle(color = '#ffeb3b', width = 20) {
  // Converts a highlight definition into an OpenLayers rendering style.
  return new Style({
    stroke: new Stroke({
      color,
      width: Math.max(1, width),
      lineCap: 'round',
      lineJoin: 'round'
    })
  })
}

function applyEntry(entry, reverse) {
  // Applies or reverses one annotation, label, or highlighter history operation.
  const shouldAdd = (entry.type === 'add') !== reverse

  entry.items.forEach(({ feature, source }) => {
    if (shouldAdd) {
      source.addFeature(feature)
    } else {
      source.removeFeature(feature)
    }
  })
}

const MapComponent = forwardRef(function MapComponent(
  {
    imageData,
    overlayData = null,
    overlayVisible = true,
    overlayOpacity = 0.5,
    hueInverted = false,
    edgeDetected = false,
    activeTool = null,

    bandSelection = { r: 3, g: 2, b: 1 },
    bandStrengths = { r: 0, g: 0, b: 0 },

    highlightLayers = [],
    activeHighlightId = null,
    highlightSize = DEFAULT_HIGHLIGHT_SIZE,

    annotations = [],
    onAnnotationsChange,
    selectedAnnotationId,
    onSelectedAnnotationChange,
    selectedLabelId = null,
    labelClasses = []
  },
  ref
) {
  // Hosts raster, annotation, drawing, and prediction layers in a projected OpenLayers map.
  // Map and layer references
  const mapElement = useRef(null)
  const mapInstance = useRef(null)
  const vectorSource = useRef(null)
  const annotationLayerRef = useRef(null)

  const rasterLayerRef = useRef(null)
  const overlayLayerRef = useRef(null)
  const overlayRasterLayerRef = useRef(null)

  const rasterExtentRef = useRef(null)
  const rasterProjectionRef = useRef(null)

  // Drawing and selection
  const drawInteraction = useRef(null)
  const selectInteraction = useRef(null)

  const selectedFeatureIdRef = useRef(selectedAnnotationId)
  selectedFeatureIdRef.current = selectedAnnotationId

  // Label visibility
  const visibilityRef = useRef(new Set())
  const visibleIds = new Set()

  for (const c of labelClasses) {
    if (c.visible === false) continue

    visibleIds.add(c.id)

    for (const sub of c.subclasses || []) {
      if (sub.visible !== false) {
        visibleIds.add(sub.id)
      }
    }
  }

  visibilityRef.current = visibleIds

  const canDraw =
    selectedLabelId != null &&
    visibleIds.has(selectedLabelId)

  const isVisible = feature =>
    feature.get('labelId') == null ||
    visibilityRef.current.has(feature.get('labelId'))

  // Undo and redo history
  const undoStack = useRef([])
  const redoStack = useRef([])

  const annotationsChangeRef = useRef(onAnnotationsChange)
  const selectionChangeRef = useRef(onSelectedAnnotationChange)

  annotationsChangeRef.current = onAnnotationsChange
  selectionChangeRef.current = onSelectedAnnotationChange

  const [mapReady, setMapReady] = useState(false)

  // Current highlighter settings
  const latest = useRef({})

  latest.current = {
    highlightLayers,
    activeHighlightId,
    highlightSize,
    overlayVisible
  }

  // Independent highlight sources and layers
  const highlightRegistry = useRef({})

  highlightLayers.forEach(def => {
    if (highlightRegistry.current[def.id]) return

    const source = new VectorSource()

    const layer = new VectorLayer({
      source,
      opacity: 0.5,
      updateWhileAnimating: true,
      updateWhileInteracting: true,

      style: (feature, resolution) => {
        const current = latest.current.highlightLayers.find(
          l => l.id === def.id
        )

        const mapUnits =
          feature.get('size') ??
          DEFAULT_HIGHLIGHT_SIZE * resolution

        return createHighlightStyle(
          current?.color,
          mapUnits / resolution
        )
      }
    })

    highlightRegistry.current[def.id] = {
      source,
      layer
    }
  })

  // Serialize training annotations for persistence and ML
  const getAnnotations = useCallback((features = null) => {
    // Export visible map features with the projection used to create their geometry.
    if (!mapInstance.current || !vectorSource.current) {
      return []
    }

    const projection = mapInstance.current
      .getView()
      .getProjection()

    const collection = new GeoJSON().writeFeaturesObject(
      features || vectorSource.current.getFeatures(),
      {
        dataProjection: projection,
        featureProjection: projection
      }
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

  const notifyAnnotationsChanged = useCallback(
    (features = null) => {
      annotationsChangeRef.current?.(
        getAnnotations(features)
      )
    },
    [getAnnotations]
  )

  // Expose map operations to TrainingWorkspace
  useImperativeHandle(ref, () => ({
    undo() {
      const entry = undoStack.current.pop()
      if (!entry) return

      applyEntry(entry, true)
      redoStack.current.push(entry)

      const affectsAnnotations = entry.items.some(
        item => item.source === vectorSource.current
      )

      if (affectsAnnotations) {
        if (
          entry.type === 'add' &&
          entry.items.some(
            item =>
              item.source === vectorSource.current &&
              String(item.feature.getId()) ===
              String(selectedFeatureIdRef.current)
          )
        ) {
          selectionChangeRef.current?.(null)
        }

        notifyAnnotationsChanged()
      }
    },

    redo() {
      const entry = redoStack.current.pop()
      if (!entry) return

      applyEntry(entry, false)
      undoStack.current.push(entry)

      const affectsAnnotations = entry.items.some(
        item => item.source === vectorSource.current
      )

      if (affectsAnnotations) {
        notifyAnnotationsChanged()
      }
    },

    getZoom() {
      return mapInstance.current?.getView().getZoom() ?? null
    }
  }), [notifyAnnotationsChanged])

    // Initialize the map and raster layers
  useEffect(() => {
    if (!imageData?.preview || !mapElement.current) return undefined

    const width = Number(imageData.width) || 1
    const height = Number(imageData.height) || 1

    const projectionFromMetadata = imageData.crs
      ? getProjection(imageData.crs)
      : null

    const projection = projectionFromMetadata || new Projection({
      code: 'IMAGE_PIXELS',
      units: 'pixels',
      extent: [0, 0, width, height]
    })

    const extent =
      projectionFromMetadata && imageData.bounds?.length === 4
        ? imageData.bounds.map(Number)
        : [0, 0, width, height]

    rasterExtentRef.current = extent
    rasterProjectionRef.current = projection

    // Use georeferenced bounds when a CRS is available; otherwise map pixel origin to [0, 0].
    // Preview fallback preserves our existing coordinate convention.
    const previewSource = new ImageStatic({
      url: imageData.preview,
      imageExtent: extent,
      projection,
      interpolate: false
    })

    const previewLayer = new ImageLayer({
      source: previewSource,
      className: 'raster-layer'
    })

    // Native-resolution raster for band manipulation
    const rasterLayer = new TileLayer({
      source: null,
      visible: false
    })

    rasterLayerRef.current = rasterLayer

    const overlayLayer = new ImageLayer({
      source: null,
      opacity: overlayOpacity,
      visible: false
    })

    overlayLayerRef.current = overlayLayer

    const overlayRasterLayer = new TileLayer({
      source: null,
      opacity: overlayOpacity,
      visible: false,
      preload: 0
    })

    overlayRasterLayerRef.current = overlayRasterLayer

    // Training annotations
    const annotationSource = new VectorSource()

    const annotationLayer = new VectorLayer({
      source: annotationSource
    })

    const defaultStyle = annotationLayer.getStyleFunction()
    const editingStyles = createLabelEditingStyle()

    annotationLayer.setStyle((feature, resolution) => {
      if (!isVisible(feature)) return undefined

      if (
        selectedFeatureIdRef.current != null &&
        String(feature.getId()) ===
        String(selectedFeatureIdRef.current)
      ) {
        return (
          editingStyles[feature.getGeometry().getType()] ||
          defaultStyle(feature, resolution)
        )
      }

      return defaultStyle(feature, resolution)
    })

    annotationLayerRef.current = annotationLayer
    vectorSource.current = annotationSource

    undoStack.current = []
    redoStack.current = []

    Object.values(highlightRegistry.current).forEach(
      ({ source }) => source.clear()
    )

    // Preserve the coordinate system used by saved annotations
    const map = new Map({
      target: mapElement.current,

      layers: [
        previewLayer,
        rasterLayer,
        overlayRasterLayer,
        overlayLayer,
        annotationLayer
      ],

      view: new View({
        projection,
        center: [
          (extent[0] + extent[2]) / 2,
          (extent[1] + extent[3]) / 2
        ],
        extent,
        showFullExtent: true,
        zoom: 1,
        minZoom: -4,
        maxZoom: 24
      })
    })

    mapInstance.current = map

    let cancelled = false
    let nativeSource = null

    // Only enable native rendering when its coordinates
    // are compatible with the annotation coordinate system.
    if (projectionFromMetadata && (imageData.file || imageData.url)) {
      nativeSource = new GeoTIFF({
        sources: [
          imageData.file
            ? { blob: imageData.file }
            : { url: imageData.url }
        ],
        convertToRGB: false,
        normalize: false,
        interpolate: false,
        transition: 0
      })

      nativeSource.getView()
        .then(viewOptions => {
          if (cancelled) return

          const nativeProjection =
            typeof viewOptions.projection === 'string'
              ? getProjection(viewOptions.projection)
              : viewOptions.projection

          if (
            nativeProjection?.getCode() !== projection.getCode()
          ) {
            console.warn(
              'Native raster projection differs from annotation projection.'
            )
            return
          }

          rasterLayer.setSource(nativeSource)
          rasterLayer.setVisible(true)
          previewLayer.setVisible(false)
        })
        .catch(error => {
          if (!cancelled) {
            console.error('Native raster initialization failed:', error)
          }
        })
    }

    map.updateSize()

    const mapSize = map.getSize()

    if (mapSize) {
      map.getView().fit(extent, {
        size: mapSize,
        padding: [24, 24, 24, 24]
      })
    }

    setMapReady(true)

    return () => {
      cancelled = true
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

      rasterLayer.setSource(null)
      nativeSource?.dispose()

      mapInstance.current = null
      vectorSource.current = null
      annotationLayerRef.current = null
      rasterLayerRef.current = null
      overlayLayerRef.current = null
      overlayRasterLayerRef.current = null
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

    // Apply selected bands and intensity adjustments
  useEffect(() => {
    const layer = rasterLayerRef.current

    if (!layer || !mapReady || !imageData) return

    const bandCount = Number(imageData.bands) || 1

    const pick = n =>
      Math.min(Math.max(Number(n) || 1, 1), bandCount)

    const scale = value =>
      Math.max(
        0.01,
        value > 0
          ? -value / 200 + 1
          : (-value / 45) ** 2 + 1
      )

    const mean = channel =>
      Number(imageData.mean?.[pick(bandSelection[channel]) - 1])

    const std = channel =>
      Number(imageData.std?.[pick(bandSelection[channel]) - 1])

    const low = channel =>
      Number.isFinite(mean(channel)) &&
      Number.isFinite(std(channel))
        ? mean(channel) - 2 * std(channel)
        : 0

    const high = channel =>
      Number.isFinite(mean(channel)) &&
      Number.isFinite(std(channel))
        ? mean(channel) + 4 * std(channel)
        : 255

    const range = channel =>
      Math.max(1e-6, high(channel) - low(channel))

    layer.setStyle({
      color: [
        'array',

        ['/',
          ['-', ['band', pick(bandSelection.r)], low('r')],
          scale(bandStrengths.r) * range('r')
        ],

        ['/',
          ['-', ['band', pick(bandSelection.g)], low('g')],
          scale(bandStrengths.g) * range('g')
        ],

        ['/',
          ['-', ['band', pick(bandSelection.b)], low('b')],
          scale(bandStrengths.b) * range('b')
        ],

        1
      ]
    })
  }, [bandSelection, mapReady, imageData, bandStrengths])

    // Load the verification overlay and its edge representation
  useEffect(() => {
    const rasterLayer = overlayRasterLayerRef.current
    const previewLayer = overlayLayerRef.current

    if (!rasterLayer || !mapReady) return undefined

    rasterLayer.setVisible(false)
    rasterLayer.setSource(null)

    if (previewLayer) {
      previewLayer.setVisible(false)
      previewLayer.setSource(null)
    }

    if (!overlayData?.file) return undefined

    // Avoid displaying an overlay in an incompatible CRS
    if (overlayData.crs !== imageData?.crs) {
      console.error('Overlay CRS does not match the main image.')
      return undefined
    }

    let cancelled = false
    let activeSource = null

    const controller = new AbortController()

    const mapProjection = mapInstance.current
      ?.getView()
      ?.getProjection()

    const loadOverlay = async () => {
      try {
        let blob = overlayData.file

        // Request full-resolution edge detection from Flask
        if (edgeDetected) {
          const formData = new FormData()

          formData.append(
            'file',
            overlayData.file,
            overlayData.file.name || 'overlay.tif'
          )

          const response = await fetch('/api/edge-detection', {
            method: 'POST',
            body: formData,
            signal: controller.signal
          })

          if (!response.ok) {
            const error = await response.json().catch(() => ({}))

            throw new Error(
              error.error || 'Full-resolution edge detection failed'
            )
          }

          blob = await response.blob()
        }

        if (cancelled) return

        // Pixel-coordinate fallback for unsupported projections
        if (mapProjection?.getCode() === 'IMAGE_PIXELS') {
          if (
            !edgeDetected &&
            overlayData.preview &&
            Number(overlayData.width) === Number(imageData.width) &&
            Number(overlayData.height) === Number(imageData.height) &&
            JSON.stringify(overlayData.transform) ===
              JSON.stringify(imageData.transform)
          ) {
            previewLayer.setSource(new ImageStatic({
              url: overlayData.preview,
              imageExtent: rasterExtentRef.current,
              projection: mapProjection,
              interpolate: false
            }))

            previewLayer.setVisible(latest.current.overlayVisible)
          } else {
            console.warn(
              'Overlay requires a compatible map projection.'
            )
          }

          return
        }

        activeSource = new GeoTIFF({
          sources: [{ blob }],
          normalize: false,
          convertToRGB: false,
          interpolate: false,
          transition: 0
        })

        const viewOptions = await activeSource.getView()

        if (cancelled) return

        const sourceProjection =
          typeof viewOptions.projection === 'string'
            ? getProjection(viewOptions.projection)
            : viewOptions.projection

        if (
          sourceProjection?.getCode() !== mapProjection?.getCode()
        ) {
          throw new Error('Overlay projection is incompatible.')
        }

        rasterLayer.setSource(activeSource)

        // Display edge results in grayscale
        if (edgeDetected) {
          rasterLayer.setStyle({
            color: [
              'array',
              ['band', 1],
              ['band', 1],
              ['band', 1],
              ['case', ['>', ['band', 1], 0], 1, 0]
            ]
          })
        }

        // Preserve classification colors
        else if (overlayData.preview_mode === 'palette') {
          const colorTable = overlayData.color_table || {}

          const palette = Array.from(
            { length: 256 },
            (_, value) => {
              const color =
                colorTable[String(value)] || [0, 0, 0, 0]

              const [
                red = 0,
                green = 0,
                blue = 0,
                alpha = 255
              ] = color

              return `rgba(${red}, ${green}, ${blue}, ${alpha / 255})`
            }
          )

          rasterLayer.setStyle({
            color: ['palette', ['band', 1], palette]
          })
        }

        // Single-band overlay
        else if (Number(overlayData.bands) === 1) {
          rasterLayer.setStyle({
            color: [
              'array',
              ['/', ['band', 1], 255],
              ['/', ['band', 1], 255],
              ['/', ['band', 1], 255],
              1
            ]
          })
        }

        // RGB overlay
        else if (Number(overlayData.bands) >= 3) {
          rasterLayer.setStyle({
            color: [
              'array',
              ['/', ['band', 1], 255],
              ['/', ['band', 2], 255],
              ['/', ['band', 3], 255],
              1
            ]
          })
        }

        else {
          rasterLayer.setStyle(undefined)
        }

        rasterLayer.setVisible(latest.current.overlayVisible)

      } catch (error) {
        if (!cancelled && error.name !== 'AbortError') {
          console.error('Overlay loading failed:', error)
          rasterLayer.setVisible(false)
        }
      }
    }

    loadOverlay()

    return () => {
      cancelled = true
      controller.abort()

      rasterLayer.setSource(null)
      activeSource?.dispose()
    }

  }, [edgeDetected, overlayData, imageData, mapReady])

  // Synchronize overlay visibility and opacity
  useEffect(() => {
    const layers = [
      overlayLayerRef.current,
      overlayRasterLayerRef.current
    ]

    layers.forEach(layer => {
      if (!layer) return

      layer.setOpacity(overlayOpacity)

      layer.setVisible(
        Boolean(overlayData) &&
        overlayVisible &&
        Boolean(layer.getSource())
      )
    })

  }, [overlayOpacity, overlayVisible, overlayData, edgeDetected, mapReady])

    // Attach highlight layers to the map
  useEffect(() => {
    const map = mapInstance.current

    if (!map || !mapReady) return undefined

    const layers = Object.values(highlightRegistry.current)
      .map(({ layer }) => layer)

    layers.forEach(layer => map.addLayer(layer))

    return () => {
      layers.forEach(layer => map.removeLayer(layer))
    }
  }, [mapReady, highlightLayers])

  // Synchronize highlight color and visibility
  useEffect(() => {
    highlightLayers.forEach(def => {
      const entry = highlightRegistry.current[def.id]

      if (!entry) return

      entry.layer.setVisible(def.visible !== false)
      entry.layer.changed()
    })
  }, [highlightLayers, mapReady])

  const activeHighlightVisible = highlightLayers.some(
    layer =>
      layer.id === activeHighlightId &&
      layer.visible !== false
  )

  // Drawing interactions
  useEffect(() => {
    const map = mapInstance.current

    if (!map || !mapReady) return undefined

    if (drawInteraction.current) {
      map.removeInteraction(drawInteraction.current)
      drawInteraction.current = null
    }

    const isHighlighter = activeTool === 'Highlighter'

    const drawType = {
      Point: 'Point',
      Line: 'LineString',
      Polygon: 'Polygon'
    }[activeTool]

    let targetSource

    if (isHighlighter) {
      const entry = highlightRegistry.current[activeHighlightId]

      if (!entry || !activeHighlightVisible) {
        return undefined
      }

      targetSource = entry.source

    } else {
      // Training annotations require a visible, selected label
      if (!drawType || !vectorSource.current || !canDraw) {
        return undefined
      }

      targetSource = vectorSource.current
    }

    const draw = isHighlighter
      ? new Draw({
          source: targetSource,
          type: 'LineString',
          freehand: true,
          stopClick: true,

          style: () => {
            const {
              highlightLayers: defs,
              activeHighlightId: id,
              highlightSize: size
            } = latest.current

            return createHighlightStyle(
              defs.find(layer => layer.id === id)?.color,
              size
            )
          }
        })
      : new Draw({
          source: targetSource,
          type: drawType
        })

    if (isHighlighter) {
      draw.getOverlay().setOpacity(0.5)
    }

    draw.on('drawend', event => {
      event.feature.setId(crypto.randomUUID())

      if (isHighlighter) {
        const resolution = map.getView().getResolution() || 1

        event.feature.set(
          'size',
          latest.current.highlightSize * resolution
        )

      } else {
        event.feature.set('labelId', selectedLabelId)
      }

      undoStack.current.push({
        type: 'add',
        items: [{
          feature: event.feature,
          source: targetSource
        }]
      })

      redoStack.current = []

      // Only training annotations are persisted
      if (!isHighlighter) {
        const features = vectorSource.current.getFeatures()

        if (!features.includes(event.feature)) {
          features.push(event.feature)
        }

        notifyAnnotationsChanged(features)
      }
    })

    map.addInteraction(draw)
    drawInteraction.current = draw

    return () => {
      draw.abortDrawing()
      map.removeInteraction(draw)

      if (drawInteraction.current === draw) {
        drawInteraction.current = null
      }
    }

  }, [
    activeTool,
    mapReady,
    activeHighlightId,
    activeHighlightVisible,
    selectedLabelId,
    canDraw,
    notifyAnnotationsChanged
  ])

  // Eraser interaction for verification highlights only
  useEffect(() => {
    const map = mapInstance.current

    if (!map || !mapReady || activeTool !== 'Eraser') {
      return undefined
    }

    let erased = []

    const eraseAt = pixel => {
      const entries = Object.values(highlightRegistry.current)
        .filter(entry => entry.layer.getVisible())

      const hits = []

      map.forEachFeatureAtPixel(
        pixel,

        (feature, layer) => {
          const entry = entries.find(e => e.layer === layer)

          if (entry) {
            hits.push({
              feature,
              source: entry.source
            })
          }
        },

        {
          layerFilter: layer =>
            entries.some(entry => entry.layer === layer),

          hitTolerance: 4
        }
      )

      hits.forEach(hit => {
        if (erased.some(entry => entry.feature === hit.feature)) {
          return
        }

        hit.source.removeFeature(hit.feature)
        erased.push(hit)
      })
    }

    const recordErased = () => {
      if (erased.length) {
        undoStack.current.push({
          type: 'remove',
          items: erased
        })

        redoStack.current = []
      }

      erased = []
    }

    const eraser = new PointerInteraction({
      handleDownEvent: event => {
        erased = []
        eraseAt(event.pixel)
        return true
      },

      handleDragEvent: event => {
        eraseAt(event.pixel)
      },

      handleUpEvent: () => {
        recordErased()
        return false
      }
    })

    map.addInteraction(eraser)

    const element = map.getTargetElement()

    if (element) {
      element.style.cursor = 'crosshair'
    }

    return () => {
      recordErased()
      map.removeInteraction(eraser)

      if (element) {
        element.style.cursor = ''
      }
    }

  }, [activeTool, mapReady])
  return (
    <div
      ref={mapElement}
      className={`openlayers-map${hueInverted && Number(imageData?.bands) >= 3 ? ' hue-inverted' : ''}${hueInverted && Number(imageData?.bands) < 3 ? ' tone-inverted' : ''}`}
      aria-label="GeoTIFF map viewport"
    />
  )
})

export default MapComponent
