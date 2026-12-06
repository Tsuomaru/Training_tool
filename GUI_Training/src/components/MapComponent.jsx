import { useEffect, useRef, useImperativeHandle, forwardRef, useState } from 'react'
import Map from 'ol/Map.js'
import View from 'ol/View.js'
import ImageLayer from 'ol/layer/Image.js'
import ImageStatic from 'ol/source/ImageStatic.js'
import VectorLayer from 'ol/layer/Vector.js'
import VectorSource from 'ol/source/Vector.js'
import Stroke from 'ol/style/Stroke.js'
import Style from 'ol/style/Style.js'
import Draw from 'ol/interaction/Draw.js'
import PointerInteraction from 'ol/interaction/Pointer'
import { get as getProjection } from 'ol/proj.js'
import Projection from 'ol/proj/Projection.js'
import 'ol/ol.css'
// import TileLayer from 'ol/layer/Tile'
import TileLayer from 'ol/layer/WebGLTile.js'
import GeoTIFF from 'ol/source/GeoTIFF.js'

// Build the OpenLayers stroke style used for highlight lines and their drawing preview.
function createHighlightStyle(color = '#ffeb3b', width = 20) {
  return new Style({
    stroke: new Stroke({
      color: color,
      width: Math.max(1, width),
      lineCap: 'round',
      lineJoin: 'round'
    })
  })
}

// Undo/redo entries hold { type: 'add' | 'remove', items: [{ feature, source }] }
// so a single entry can span several highlight layers (e.g. one erase drag).
// Apply or reverse one recorded annotation operation for undo and redo.
function applyEntry(entry, reverse) {
  const shouldAdd = (entry.type === 'add') !== reverse
  entry.items.forEach(({ feature, source }) => {
    if (shouldAdd) source.addFeature(feature)
    else source.removeFeature(feature)
  })
}

// Default brush width, measured in screen pixels when a stroke is created.
const DEFAULT_HIGHLIGHT_SIZE = 20 // screen pixels at the zoom level the stroke was drawn

// Owns the OpenLayers map, raster layers, drawing interactions, and undo/redo history.
const MapComponent = forwardRef(function MapComponent(
  { imageData, overlayData = null, overlayVisible = true, overlayOpacity = 0.5, hueInverted = false, edgeDetected = false, activeTool = null,
    bandSelection = {r:3,g:2,b:1}, 
    bandStrengths = {r:0,g:0,b:0},
    highlightLayers = [], activeHighlightId = null,
    highlightSize = DEFAULT_HIGHLIGHT_SIZE },
  ref
) {
  // Keep OpenLayers objects and history outside React rendering state.
  const mapElement = useRef(null)
  const mapInstance = useRef(null)
  const vectorSource = useRef(null)
  const rasterLayerRef = useRef(null)
  const overlayLayerRef = useRef(null) // preview-based edge layer
  const overlayRasterLayerRef = useRef(null) // native-resolution GeoTIFF layer
  const rasterExtentRef = useRef(null)
  const rasterProjectionRef = useRef(null)
  const drawInteraction = useRef(null)
  const undoStack = useRef([])
  const redoStack = useRef([])
  const [mapReady, setMapReady] = useState(false)

  // always-current copy of the highlighter props
  // safe to be read by Openlayers callbacks
  const latest = useRef({})
  latest.current = { highlightLayers, activeHighlightId, highlightSize }

  
  // Store one vector source and layer for each independently colored highlight group.
  const highlightRegistry = useRef({})
  highlightLayers.forEach(def => {
    if (highlightRegistry.current[def.id]) return
    // one VectorSource + VectorLayer per highlight color
    const source = new VectorSource()
    const layer = new VectorLayer({
      source,
      opacity: 0.5, // opacity applied to whole layer (won't get darker with overlapping highlights)
      updateWhileAnimating: true,
      updateWhileInteracting: true,
      style: (feature, resolution) => {
        const current = latest.current.highlightLayers.find(l => l.id === def.id)
        // Get stroke size from the stroke itself (not a global layer size)
        const mapUnits = feature.get('size') ?? DEFAULT_HIGHLIGHT_SIZE * resolution
        return createHighlightStyle(current?.color, mapUnits / resolution)
      }
    })
    highlightRegistry.current[def.id] = { source, layer }
  })

  // Expose map actions to TrainingWorkspace through its mapRef.
  useImperativeHandle(ref, () => ({
    // Remove the most recent operation and move it to the redo history.
    undo() {
      const entry = undoStack.current.pop()
      if (!entry /*|| !vectorSource.current*/) return
      applyEntry(entry, true)
      // entry.source.removeFeature(entry.feature)
      // vectorSource.current.removeFeature(feature)
      redoStack.current.push(entry)
    },
    // Reapply the most recently undone operation.
    redo() {
      const entry = redoStack.current.pop()
      if (!entry /*|| !vectorSource.current*/) return
      applyEntry(entry, false)
      // entry.source.addFeature(entry.feature)
      // vectorSource.current.addFeature(feature)
      undoStack.current.push(entry)
    },
    // Return the current map zoom level for parent components.
    getZoom() {
      return mapInstance.current?.getView().getZoom() ?? null
    },
  }), [])

  

  // Initialize the map and its main raster, overlay, and annotation layers.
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
      interpolate: true
    })

    //Using GeoTIFF + TileLayer to allow band manupulation
    const source = new GeoTIFF({
      sources: [imageData.file
        ? { blob: imageData.file }
        : { url: imageData.url }],
      convertToRGB: 'auto',
      normalize: false,
      transition: 0
    })
    const rasterLayer = new TileLayer({ source })
    rasterLayerRef.current = rasterLayer

    const overlayLayer = new ImageLayer({ source: null, opacity: overlayOpacity, visible: false })
    overlayLayerRef.current = overlayLayer
    const overlayRasterLayer = new TileLayer({ source: null, opacity: overlayOpacity, visible: false, preload: 0 })
    overlayRasterLayerRef.current = overlayRasterLayer

    source.on('change', () => {  
      if (source.getState() === 'error') console.error(source.getError())  
    })

    const annotations = new VectorSource()
    const annotationLayer = new VectorLayer({ source: annotations })
    vectorSource.current = annotations
    undoStack.current = []
    Object.values(highlightRegistry.current).forEach(({ source }) => source.clear())
    redoStack.current = []

    const map = new Map({
      target: mapElement.current,
      layers: [rasterLayer, overlayRasterLayer, overlayLayer, annotationLayer],
      // view: new View({
      //   projection,
      //   center: [(extent[0] + extent[2]) / 2, (extent[1] + extent[3]) / 2],
      //   extent,
      //   showFullExtent: true,
      //   zoom: 1,
      //   minZoom: -4,
      //   maxZoom: 24
      // })
    })
    map.setView(source.getView())

    map.updateSize()
    const mapSize = map.getSize()

    mapInstance.current = map
    setMapReady(true)

    return () => {
      setMapReady(false)
      if (drawInteraction.current) {
        map.removeInteraction(drawInteraction.current)
        drawInteraction.current = null
      }
      map.setTarget(undefined)
      mapInstance.current = null
      vectorSource.current = null
      rasterLayerRef.current = null
      overlayLayerRef.current = null
      overlayRasterLayerRef.current = null
      rasterExtentRef.current = null
      rasterProjectionRef.current = null
    }
  }, [imageData])

  // Apply selected TIFF bands and intensity settings to the main raster layer.
  useEffect(() => {  
    const layer = rasterLayerRef.current  
    if (!layer || !mapReady) return  
    const bandCount = Number(imageData?.bands) || 1
    const pick = n => Math.min(Math.max(n, 1), bandCount)
    const scale = value => Math.max(0.01, value > 0 ? -value / 200 + 1 : (-value / 45) ** 2 + 1)
    const high = channel => imageData.mean[pick(bandSelection[channel]) - 1] +
      4 * imageData.std[pick(bandSelection[channel]) - 1]
    const low = channel => imageData.mean[pick(bandSelection[channel]) - 1] -
      2 * imageData.std[pick(bandSelection[channel]) - 1]
    const range = channel => Math.max(1e-6, high(channel) - low(channel))

    layer.setStyle({
      color: [
        'array',
        ['/', ['-', ['band', pick(bandSelection.r)], low('r')], scale(bandStrengths.r) * range('r')],
        ['/', ['-', ['band', pick(bandSelection.g)], low('g')], scale(bandStrengths.g) * range('g')],
        ['/', ['-', ['band', pick(bandSelection.b)], low('b')], scale(bandStrengths.b) * range('b')],
        1
      ]
    }) 
  }, [bandSelection, mapReady, imageData, bandStrengths])


  // Load the original overlay or request a full-resolution edge TIFF from Flask.
  useEffect(() => {
    const previewLayer = overlayLayerRef.current
    const rasterLayer = overlayRasterLayerRef.current
    if (!rasterLayer || !mapReady || !overlayData?.file) {
      if (previewLayer) {
        previewLayer.setVisible(false)
        previewLayer.setSource(null)
      }
      if (rasterLayer) {
        rasterLayer.setVisible(false)
        rasterLayer.setSource(null)
      }
      return undefined
    }

    let cancelled = false
    let activeSource = null
    const mapProjection = mapInstance.current?.getView()?.getProjection()
    rasterLayer.setVisible(false)
    rasterLayer.setSource(null)
    if (previewLayer) {
      previewLayer.setVisible(false)
      previewLayer.setSource(null)
    }

    // Render the single-band edge result as grayscale.
    const setGrayEdgeStyle = () => {
      rasterLayer.setStyle({
        color: ['array', ['band', 1], ['band', 1], ['band', 1], 1]
      })
    }

    // Recreate the original overlay GeoTIFF source and preserve palette rendering when present.
    const loadOriginalOverlay = () => {
      activeSource = new GeoTIFF({
        sources: [{ blob: overlayData.file }],
        projection: mapProjection || undefined,
        normalize: false,
        nodata: 0,
        interpolate: false,
        transition: 0
      })
      rasterLayer.setSource(activeSource)

      if (overlayData.preview_mode === 'palette') {
        const colorTable = overlayData.color_table || {}
        const palette = Array.from({ length: 256 }, (_, value) => {
          const color = colorTable[String(value)] || [0, 0, 0, 0]
          const [red = 0, green = 0, blue = 0, alpha = 0] = color
          return `rgba(${red}, ${green}, ${blue}, ${alpha / 255})`
        })
        rasterLayer.setStyle({ color: ['palette', ['band', 1], palette] })
      } else if (Number(overlayData.bands) === 1) {
        rasterLayer.setStyle({ color: ['array', ['band', 1], ['band', 1], ['band', 1], 1] })
      } else {
        rasterLayer.setStyle(undefined)
      }
    }

    if (!edgeDetected) {
      loadOriginalOverlay()
    } else {
      // Run edge detection against the original uploaded TIFF on the backend.
      // The backend processes it in tiles and returns a georeferenced TIFF at
      // the source raster's exact width, height, transform, and CRS.
      const formData = new FormData()
      formData.append('file', overlayData.file, overlayData.file.name || 'overlay.tif')
      fetch('/api/edge-detection', { method: 'POST', body: formData })
        .then(async response => {
          if (!response.ok) {
            const error = await response.json().catch(() => ({}))
            throw new Error(error.error || 'Full-resolution edge detection failed')
          }
          return response.blob()
        })
        .then(edgeBlob => {
          if (cancelled) return
          activeSource = new GeoTIFF({
            sources: [{ blob: edgeBlob }],
            projection: mapProjection || undefined,
            normalize: false,
            nodata: 0,
            interpolate: false,
            transition: 0
          })
          rasterLayer.setSource(activeSource)
          setGrayEdgeStyle()
          rasterLayer.setVisible(overlayVisible)
        })
        .catch(error => {
          if (!cancelled) {
            console.error(error)
            window.alert(error.message)
            rasterLayer.setVisible(false)
          }
        })
    }

    return () => {
      cancelled = true
      if (activeSource) activeSource.dispose?.()
    }
  }, [edgeDetected, overlayData, mapReady])

  // Keep overlay visibility and opacity synchronized with the workspace controls.
  useEffect(() => {
    const rasterLayer = overlayRasterLayerRef.current
    if (!rasterLayer) return
    rasterLayer.setOpacity(overlayOpacity)
    const hasSource = Boolean(rasterLayer.getSource())
    rasterLayer.setVisible(Boolean(overlayData) && overlayVisible && hasSource)
  }, [overlayOpacity, overlayVisible, overlayData, edgeDetected, mapReady])

  // Add the registered highlight vector layers to the initialized map.
  useEffect(() => {
    const map = mapInstance.current
    if (!map || !mapReady) return undefined
    const layers = Object.values(highlightRegistry.current).map(({ layer }) => layer)
    layers.forEach(layer => map.addLayer(layer))
    return () => layers.forEach(layer => map.removeLayer(layer))
  }, [mapReady])

  // Reflect each highlight layer's selected color and visibility on the map.
  useEffect(() => {
    highlightLayers.forEach(def => {
      const entry = highlightRegistry.current[def.id]
      if (!entry) return
      entry.layer.setVisible(def.visible !== false)
      entry.layer.changed()
    })
  }, [highlightLayers])

  const activeHighlightVisible =
    highlightLayers.find(l => l.id === activeHighlightId)?.visible !== false

  // Create the active drawing interaction for points, lines, polygons, or highlights.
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
      // Don't draw onto a hidden layer; the stroke would be invisible.
      if (!entry || !activeHighlightVisible) return undefined
      targetSource = entry.source
    } else {
      if (!drawType || !vectorSource.current) return undefined
      targetSource = vectorSource.current
    }

    const draw = isHighlighter
      ? new Draw({
          source: targetSource,
          type: 'LineString',
          freehand: true,
          stopClick: true,
          // sketch preview: current color + current size (screen pixels)
          style: () => {
            const { highlightLayers: defs, activeHighlightId: id, highlightSize: size } = latest.current
            return createHighlightStyle(defs.find(l => l.id === id)?.color, size)
          }
        })
      : new Draw({ source: targetSource, type: drawType })

    draw.getOverlay().set('updateWhileAnimating', true)
    if (isHighlighter) draw.getOverlay().setOpacity(0.5)

    draw.on('drawend', event => {
      if (isHighlighter) {
        // Store this stroke's own size in map units so later size changes
        // (and other strokes in the same layer) are unaffected.
        const resolution = map.getView().getResolution()
        event.feature.set('size', latest.current.highlightSize * resolution)
      }
      undoStack.current.push({
        type: 'add',
        items: [{ feature: event.feature, source: targetSource }]
      })
      redoStack.current = []
    })

    map.addInteraction(draw)
    drawInteraction.current = draw

    return () => {
      map.removeInteraction(draw)
      if (drawInteraction.current === draw) drawInteraction.current = null
    }
  }, [activeTool, mapReady, activeHighlightId, activeHighlightVisible])

  // Eraser: removes highlight strokes from any visible highlight layer
  useEffect(() => {
    const map = mapInstance.current
    if (!map || !mapReady || activeTool !== 'Eraser') return undefined

    const entries = Object.values(highlightRegistry.current)
    let erased = []

    // Find highlight features under the pointer and remove each feature only once per drag.
    const eraseAt = pixel => {
      const hits = []
      map.forEachFeatureAtPixel(
        pixel,
        (feature, layer) => {
          const entry = entries.find(e => e.layer === layer)
          if (entry) hits.push({ feature, source: entry.source })
        },
        { layerFilter: layer => entries.some(e => e.layer === layer), hitTolerance: 4 }
      )
      hits.forEach(hit => {
        if (erased.some(e => e.feature === hit.feature)) return
        hit.source.removeFeature(hit.feature)
        erased.push(hit)
      })
    }

    const eraser = new PointerInteraction({
      handleDownEvent: event => {
        erased = []
        eraseAt(event.pixel)
        return true // capture the drag so the map doesn't pan
      },
      handleDragEvent: event => eraseAt(event.pixel),
      handleUpEvent: () => {
        if (erased.length) {
          undoStack.current.push({ type: 'remove', items: erased })
          redoStack.current = []
        }
        erased = []
        return false
      }
    })

    map.addInteraction(eraser)
    const el = map.getTargetElement()
    if (el) el.style.cursor = 'crosshair'

    return () => {
      map.removeInteraction(eraser)
      if (el) el.style.cursor = ''
    }
  }, [activeTool, mapReady])

  // The map target is an otherwise empty element managed directly by OpenLayers.
  return (
    <div
      ref={mapElement}
      className={`openlayers-map${hueInverted && Number(imageData?.bands) >= 3 ? ' hue-inverted' : ''}${hueInverted && Number(imageData?.bands) < 3 ? ' tone-inverted' : ''}`}
      aria-label="GeoTIFF map viewport"
    />
  )
})

export default MapComponent
