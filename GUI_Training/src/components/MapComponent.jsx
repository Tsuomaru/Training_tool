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
function applyEntry(entry, reverse) {
  const shouldAdd = (entry.type === 'add') !== reverse
  entry.items.forEach(({ feature, source }) => {
    if (shouldAdd) source.addFeature(feature)
    else source.removeFeature(feature)
  })
}

const DEFAULT_HIGHLIGHT_SIZE = 20 // screen pixels at the zoom level the stroke was drawn

const MapComponent = forwardRef(function MapComponent(
  { imageData, overlayData = null, overlayVisible = true, overlayOpacity = 0.5, hueInverted = false, edgeDetected = false, activeTool = null,
    bandSelection = {r:3,g:2,b:1}, 
    bandStrengths = {r:0,g:0,b:0},
    highlightLayers = [], activeHighlightId = null,
    highlightSize = DEFAULT_HIGHLIGHT_SIZE },
  ref
) {
  const mapElement = useRef(null)
  const mapInstance = useRef(null)
  const vectorSource = useRef(null)
  const rasterLayerRef = useRef(null)
  const overlayLayerRef = useRef(null)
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

  useImperativeHandle(ref, () => ({
    undo() {
      const entry = undoStack.current.pop()
      if (!entry /*|| !vectorSource.current*/) return
      applyEntry(entry, true)
      // entry.source.removeFeature(entry.feature)
      // vectorSource.current.removeFeature(feature)
      redoStack.current.push(entry)
    },
    redo() {
      const entry = redoStack.current.pop()
      if (!entry /*|| !vectorSource.current*/) return
      applyEntry(entry, false)
      // entry.source.addFeature(entry.feature)
      // vectorSource.current.addFeature(feature)
      undoStack.current.push(entry)
    },
    getZoom() {
      return mapInstance.current?.getView().getZoom() ?? null
    },
  }), [])

  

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
    // rasterExtentRef.current = extent
    // rasterProjectionRef.current = projection

    // const rasterLayer = new ImageLayer({
    //   source: rasterSource,
    //   className: 'raster-layer'
    // })
    // rasterLayerRef.current = rasterLayer
    // rasterExtentRef.current = extent
    // rasterProjectionRef.current = projection

    //Using GeoTIFF + TileLayer to allow band manupulation
    // const res = fetch(imageData.url, {credentials: 'include' })
    // const blob = res.blob()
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

    source.on('change', () => {  
      if (source.getState() === 'error') console.error(source.getError())  
    })
    // console.log('GeoTIFF url:', imageData.url)
    // console.log('GeoTIFF file:', imageData.file)
    // console.log('Max:', imageData.max)
    // console.log('Min:', imageData.min)
    // console.log('Mean:', imageData.max)
    // console.log('Standard Deviation:', imageData.std)

    // console.log('Max dtype:', typeof(imageData.max))
    // console.log('Min dtype:', typeof(imageData.min))

    const annotations = new VectorSource()
    const annotationLayer = new VectorLayer({ source: annotations })
    vectorSource.current = annotations
    undoStack.current = []
    Object.values(highlightRegistry.current).forEach(({ source }) => source.clear())
    redoStack.current = []

    const map = new Map({
      target: mapElement.current,
      layers: [rasterLayer, overlayLayer, annotationLayer],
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
    // if (mapSize) {
    //   map.getView().fit(extent, { size: mapSize, padding: [24, 24, 24, 24] })
    // }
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
      rasterExtentRef.current = null
      rasterProjectionRef.current = null
    }
  }, [imageData])

  useEffect(() => {  
    const layer = rasterLayerRef.current  
    if (!layer || !mapReady) return  
    const bandCount = Number(imageData?.bands) || 1  
    const pick = n => Math.min(Math.max(n, 1), bandCount)  
    layer.setStyle({  
      color: [  // stretches the color to 4 standard deviations above the mean (multiplied by the slider values)
        'array',  
        ['/', ['band', pick(bandSelection.r)], ((100-bandStrengths.r)/100)*
                                              (imageData.mean[pick(bandSelection.r)-1] + 4*imageData.std[pick(bandSelection.r)-1]) ],  
        ['/', ['band', pick(bandSelection.g)], ((100-bandStrengths.g)/100)*
                                              (imageData.mean[pick(bandSelection.g)-1] + 4*imageData.std[pick(bandSelection.g)-1]) ],  
        ['/', ['band', pick(bandSelection.b)], ((100-bandStrengths.b)/100)*
                                              (imageData.mean[pick(bandSelection.b)-1] + 4*imageData.std[pick(bandSelection.b)-1]) ],  
        1  
      ]
    }) 
    // console.log("Band Selection:", bandSelection)
    // console.log("Band Strengths:", bandStrengths)
  }, [bandSelection, mapReady, imageData, bandStrengths])


  useEffect(() => {
    const layer = overlayLayerRef.current
    if (!layer || !mapReady || !overlayData?.preview) {
      if (layer) {
        layer.setVisible(false)
        layer.setSource(null)
      }
      return undefined
    }

    const width = Number(overlayData.width) || Number(imageData?.width) || 1
    const height = Number(overlayData.height) || Number(imageData?.height) || 1
    const projectionFromMetadata = overlayData.crs
      ? getProjection(overlayData.crs)
      : (imageData?.crs ? getProjection(imageData.crs) : null)
    const projection = projectionFromMetadata || new Projection({
      code: 'IMAGE_PIXELS',
      units: 'pixels',
      extent: [0, 0, width, height]
    })
    const extent = projectionFromMetadata && overlayData.bounds?.length === 4
      ? overlayData.bounds.map(Number)
      : [0, 0, width, height]

    let cancelled = false
    const setOverlaySource = (url, imageWidth, imageHeight) => {
      if (cancelled) return
      layer.setSource(new ImageStatic({
        url,
        imageExtent: extent,
        imageSize: [imageWidth, imageHeight],
        projection,
        interpolate: true
      }))
      layer.setOpacity(overlayOpacity)
      layer.setVisible(overlayVisible)
    }

    const originalWidth = Number(overlayData.preview_width) || Math.min(Number(overlayData.width) || 1, 1200)
    const originalHeight = Number(overlayData.preview_height) || Math.min(Number(overlayData.height) || 1, 1200)

    if (!edgeDetected) {
      setOverlaySource(overlayData.preview, originalWidth, originalHeight)
      return () => { cancelled = true }
    }

    // Sobel is applied to the overlay preview itself, so the resulting edge
    // image remains on the overlay layer and inherits that layer's opacity.
    const image = new Image()
    image.onload = () => {
      if (cancelled) return
      const canvas = document.createElement('canvas')
      canvas.width = image.naturalWidth
      canvas.height = image.naturalHeight
      const context = canvas.getContext('2d', { willReadFrequently: true })
      if (!context) return
      context.drawImage(image, 0, 0)
      const input = context.getImageData(0, 0, canvas.width, canvas.height).data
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
          const index = (y * canvas.width + x) * 4
          output.data[index] = magnitude
          output.data[index + 1] = magnitude
          output.data[index + 2] = magnitude
          output.data[index + 3] = 255
        }
      }
      if (cancelled) return
      context.putImageData(output, 0, 0)
      setOverlaySource(canvas.toDataURL('image/png'), canvas.width, canvas.height)
    }
    image.onerror = () => console.error('Could not load the overlay preview for edge detection.')
    image.src = overlayData.preview

    return () => {
      cancelled = true
      image.onload = null
      image.onerror = null
    }
  }, [edgeDetected, imageData, overlayData, overlayVisible, overlayOpacity, mapReady])

  useEffect(() => {
    const layer = overlayLayerRef.current
    if (!layer) return
    layer.setOpacity(overlayOpacity)
    layer.setVisible(Boolean(overlayData) && overlayVisible)
  }, [overlayOpacity, overlayVisible, overlayData, mapReady])

  // Add highlight layers (and remove when done)
  useEffect(() => {
    const map = mapInstance.current
    if (!map || !mapReady) return undefined
    const layers = Object.values(highlightRegistry.current).map(({ layer }) => layer)
    layers.forEach(layer => map.addLayer(layer))
    return () => layers.forEach(layer => map.removeLayer(layer))
  }, [mapReady])

  // Update highlighter visibility and colors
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

  return (
    <div
      ref={mapElement}
      className={`openlayers-map${hueInverted && Number(imageData?.bands) >= 3 ? ' hue-inverted' : ''}${hueInverted && Number(imageData?.bands) < 3 ? ' tone-inverted' : ''}`}
      aria-label="GeoTIFF map viewport"
    />
  )
})

export default MapComponent
