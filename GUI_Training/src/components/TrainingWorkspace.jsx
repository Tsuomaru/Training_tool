
import BandPanel from './BandPanel'
import LabelPanel from './LabelPanel'
import MapComponent from './MapComponent'
import HighlighterPanel, {
  DEFAULT_HIGHLIGHT_LAYERS,
  DEFAULT_HIGHLIGHT_SIZE
} from './HighlighterPanel'
import { useEffect, useRef, useState } from 'react'

// Choose default RGB band numbers while keeping them within the TIFF band count.
function defaultBandSelection(bandCount) {
  const count = Number(bandCount) || 1
  return { r: Math.min(3, count), g: Math.min(2, count), b: 1 }
}

// Clamp restored band settings to the bands available in the current image.
function validBandSelection(selection, bandCount) {
  const count = Number(bandCount) || 1
  const defaults = defaultBandSelection(count)
  return Object.fromEntries(
    Object.keys(defaults).map(channel => {
      const band = Number(selection?.[channel])
      return [channel, Number.isInteger(band) ? Math.min(Math.max(band, 1), count) : defaults[channel]]
    })
  )
}

// Validate and clamp restored display intensity values.
function validBandStrengths(strengths) {
  return Object.fromEntries(['r', 'g', 'b'].map(channel => {
    const strength = Number(strengths?.[channel])
    return [channel, Number.isFinite(strength) ? Math.min(Math.max(strength, -100), 100) : 0]
  }))
}

// Coordinates the training, verification, and analysis screens and their shared state.
function TrainingWorkspace({
  project,
  page = 'training',
  onBack,
  onOpenVerification,
  onOpenAnalysis,
  onBackToVerification,
  onBackToTraining
}) {
  // Shared workspace state is passed to the panels and map through props.
  const [imageData, setImageData] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [loadingProjectAssets, setLoadingProjectAssets] = useState(true)
  const [overlayUploading, setOverlayUploading] = useState(false)
  const [overlayData, setOverlayData] = useState(null)
  const [overlayVisible, setOverlayVisible] = useState(true)
  const [overlayOpacity, setOverlayOpacity] = useState(0.5)
  const [activeTool, setActiveTool] = useState(null)
  const [hueInverted, setHueInverted] = useState(false)
  const [edgeDetected, setEdgeDetected] = useState(false)
  const [bandSelection, setBandSelection] = useState(defaultBandSelection(1))
  const [bandStrengths, setBandStrengths] = useState( {r:0,g:0,b:0} )
  const [labelClasses, setLabelClasses] = useState([])
  const [highlightLayers, setHighlightLayers] = useState(DEFAULT_HIGHLIGHT_LAYERS)
  const [activeHighlightId, setActiveHighlightId] = useState(DEFAULT_HIGHLIGHT_LAYERS[0].id)
  const [highlightSize, setHighlightSize] = useState(DEFAULT_HIGHLIGHT_SIZE)
  const [mapResetKey, setMapResetKey] = useState(0)

  // Refs hold the imperative map API and settings needed by asynchronous callbacks.
  const mapRef = useRef(null)
  const bandSettingsRef = useRef({
    bandSelection: defaultBandSelection(1),
    bandStrengths: { r: 0, g: 0, b: 0 }
  })
  const projectSettingsLoaded = useRef(false)
  const settingsSaveTimer = useRef(null)

  // Debounce settings updates so rapid slider changes do not create many API requests.
  function scheduleBandSettingsSave(bandSelectionValue, bandStrengthsValue) {
    const settings = {
      bandSelection: bandSelectionValue,
      bandStrengths: bandStrengthsValue
    }
    bandSettingsRef.current = settings
    if (!projectSettingsLoaded.current) return

    if (settingsSaveTimer.current) clearTimeout(settingsSaveTimer.current)
    settingsSaveTimer.current = setTimeout(async () => {
      try {
        const response = await fetch(`/api/projects/${project.id}/settings`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(settings)
        })
        if (!response.ok) {
          const data = await response.json()
          throw new Error(data.error || 'Failed to save band settings')
        }
      } catch (error) {
        console.error(error)
      }
    }, 250)
  }

  // Restore saved TIFF files and display settings whenever a project is opened.
  useEffect(() => {
    let cancelled = false

    // Fetch the saved project record, then rebuild browser File objects for its TIFFs.
    async function loadProjectAssets() {
      setLoadingProjectAssets(true)
      projectSettingsLoaded.current = false

      if (!project?.id) {
        setLoadingProjectAssets(false)
        return
      }

      try {
        const response = await fetch(`/api/projects/${project.id}`)
        if (!response.ok) throw new Error('Failed to load saved project images')
        const savedProject = await response.json()
        if (cancelled) return

        // Convert each saved file URL back into a browser File for OpenLayers.
        async function restoreAsset(asset) {
          if (!asset?.url) return asset
          const fileResponse = await fetch(asset.url)
          if (!fileResponse.ok) throw new Error(`Failed to load ${asset.filename || 'saved TIFF'}`)
          const blob = await fileResponse.blob()
          const file = new File([blob], asset.filename || 'saved-image.tif', {
            type: blob.type || 'image/tiff'
          })
          return { ...asset, file }
        }

        const [mainImage, overlayImage] = await Promise.all([
          restoreAsset(savedProject.assets?.main || null),
          restoreAsset(savedProject.assets?.overlay || null)
        ])
        if (cancelled) return

        // Restore the saved band settings before enabling automatic settings saves.
        const selection = validBandSelection(
          savedProject.settings?.bandSelection,
          mainImage?.bands
        )
        const strengths = validBandStrengths(savedProject.settings?.bandStrengths)
        bandSettingsRef.current = { bandSelection: selection, bandStrengths: strengths }
        setBandSelection(selection)
        setBandStrengths(strengths)
        setImageData(mainImage)
        setOverlayData(overlayImage)
        projectSettingsLoaded.current = true
      } catch (error) {
        console.error(error)
      } finally {
        if (!cancelled) setLoadingProjectAssets(false)
      }
    }

    loadProjectAssets()
    return () => { cancelled = true }
  }, [project?.id])

  // Update one highlight layer without replacing the other layer definitions.
  function updateHighlightLayer(id, changes) {
    setHighlightLayers(current =>
      current.map(layer => (layer.id === id ? { ...layer, ...changes } : layer))
    )
  }

  // Derive page-specific rendering and controls from the navigation prop.
  const isAnalysisPage = page === 'analysis'
  const isVerificationPage = page === 'verification'

  // Clear any active drawing tool when switching between training and verification.
  useEffect(() => {
    // Do not carry an active drawing interaction between screens.
    setActiveTool(null)
  }, [page])

  // Upload the main TIFF, store its metadata and browser File, and reset image-specific settings.
  async function handleImageUpload(event) {
    const file = event.target.files[0]
    if (!file) return

    const formData = new FormData()
    formData.append('file', file)
    formData.append('project_id', project.id)
    formData.append('role', 'main')
    setUploading(true)

    try {
      const response = await fetch('/api/upload-tiff', {
        method: 'POST',
        body: formData
      })

      const data = await response.json()

      if (!response.ok) throw new Error(data.error || 'Upload failed')
      setImageData({ ...data, file: file }) // append reference to the file itself (should maybe add a url if it's being stored on the backend)
      const selection = defaultBandSelection(data.bands)
      const strengths = { r: 0, g: 0, b: 0 }
      setBandSelection(selection)
      setBandStrengths(strengths)
      scheduleBandSettingsSave(selection, strengths)

      
      setHueInverted(false)
      setOverlayVisible(true)
      setOverlayOpacity(0.5)
      setEdgeDetected(false)
      setActiveTool(null)
    } catch (error) {
      alert(error.message)
    } finally {
      setUploading(false)
      event.target.value = ''
    }
  }


  // Upload the verification overlay and restore its default visibility and opacity.
  async function handleOverlayUpload(event) {
    const file = event.target.files?.[0]
    if (!file) return
    const formData = new FormData()
    formData.append('file', file)
    formData.append('project_id', project.id)
    formData.append('role', 'overlay')
    setOverlayUploading(true)
    try {
      const response = await fetch('/api/upload-tiff', { method: 'POST', body: formData })
      const data = await response.json()
      if (!response.ok) throw new Error(data.error || 'Overlay upload failed')
      setOverlayData({ ...data, file })
      setOverlayVisible(true)
      setOverlayOpacity(0.5)
      setEdgeDetected(false)
    } catch (error) {
      alert(error.message)
    } finally {
      setOverlayUploading(false)
      event.target.value = ''
    }
  }

  // Toggle the verification image color-inversion setting.
  function toggleHue() {
    setHueInverted(current => !current)
  }

  // Toggle backend-generated full-resolution edge detection for the overlay.
  function toggleEdgeDetection() {
    setEdgeDetected(current => !current)
  }

  // channel is 'r', 'g' or 'b'; bandNumber is 1-based
  // Update one RGB channel assignment and schedule the settings to be saved.
  function changeBand(channel, bandNumber) {
    const selection = { ...bandSettingsRef.current.bandSelection, [channel]: bandNumber }
    setBandSelection(selection)
    scheduleBandSettingsSave(selection, bandSettingsRef.current.bandStrengths)
  }

  // Update one RGB channel intensity and schedule the settings to be saved.
  function changeBandStrengths(channel, strength) {
    const strengths = { ...bandSettingsRef.current.bandStrengths, [channel]: strength }
    setBandStrengths(strengths)
    scheduleBandSettingsSave(bandSettingsRef.current.bandSelection, strengths)
    // console.log("Strengths:",bandStrengths)
  }

  // Restore display defaults and clear map annotations/highlights after confirmation.
  function resetImageChanges() {
    const confirmed = window.confirm(
      'Reset band and display settings and remove all annotations and highlights? Imported images and label classes will be kept.'
    )
    if (!confirmed) return

    const selection = defaultBandSelection(imageData?.bands)
    const strengths = { r: 0, g: 0, b: 0 }
    setBandSelection(selection)
    setBandStrengths(strengths)
    scheduleBandSettingsSave(selection, strengths)
    setHighlightLayers(DEFAULT_HIGHLIGHT_LAYERS.map(layer => ({ ...layer })))
    setActiveHighlightId(DEFAULT_HIGHLIGHT_LAYERS[0].id)
    setHighlightSize(DEFAULT_HIGHLIGHT_SIZE)
    setActiveTool(null)
    setHueInverted(false)
    setEdgeDetected(false)
    setOverlayVisible(false)
    setOverlayOpacity(0.5)
    setMapResetKey(key => key + 1)
  }

  // Render the toolbar, workspace panels, map, or analysis page for the active screen.
  return (
    <div className="training-workspace">
      <header className="workspace-header">
        <h2>
          {project.name}
          {isVerificationPage ? ' — Verification' : isAnalysisPage ? ' — Analysis' : ''}
        </h2>

        {isVerificationPage ? (
          <button onClick={onBackToTraining}>
            Back to Main Project
          </button>
        ) : isAnalysisPage ? (
          <button onClick={onBackToVerification}>
            Back to Verification
          </button>
        ) : (
          <button onClick={onBack}>
            Back to Organizer
          </button>
        )}
      </header>

      {!isAnalysisPage && (
        <div className="workspace-toolbar">
          <label className="import-button">
            Import TIFF
            <input
              type="file"
              accept=".tif,.tiff"
              onChange={handleImageUpload}
              style={{ display: 'none' }}
            />
          </label>

          {isVerificationPage && (
            <label className="import-button">
              {overlayUploading ? 'Uploading…' : 'Import Overlay TIFF'}
              <input type="file" accept=".tif,.tiff" onChange={handleOverlayUpload} disabled={overlayUploading} style={{ display: 'none' }} />
            </label>
          )}

          {!isVerificationPage && (
            <button
              className={activeTool === 'Point' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Point' ? null : 'Point')}
              disabled={!imageData}
              aria-pressed={activeTool === 'Point'}
            >
              Point
            </button>
          )}

          {isVerificationPage ? (
            <button
              className={edgeDetected ? 'tool-active' : ''}
              onClick={() => setEdgeDetected(current => !current)}
              disabled={!overlayData}
              aria-pressed={edgeDetected}
              title="Toggle full-resolution class-boundary edge detection on the overlay image"
            >
              Edge
            </button>
          ) : (
            <button
              className={activeTool === 'Line' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Line' ? null : 'Line')}
              disabled={!imageData}
              aria-pressed={activeTool === 'Line'}
            >
              Line
            </button>
          )}

          {isVerificationPage && (
            <>
              <button onClick={() => setOverlayVisible(value => !value)} disabled={!overlayData} aria-pressed={overlayVisible}>
                {overlayVisible ? 'Hide Overlay' : 'Show Overlay'}
              </button>
            </>
          )}

          {!isVerificationPage && (
            <button
              className={activeTool === 'Polygon' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Polygon' ? null : 'Polygon')}
              disabled={!imageData}
              aria-pressed={activeTool === 'Polygon'}
            >
              Polygon
            </button>
          )}

          {isVerificationPage && (
            <button
              className={activeTool === 'Highlighter' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Highlighter' ? null : 'Highlighter')}
              disabled={!imageData}
              aria-pressed={activeTool === 'Highlighter'}
            >
              Highlighter
            </button>
        
          )}
          {isVerificationPage && (
            <button
              className={activeTool === 'Eraser' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Eraser' ? null : 'Eraser')}
              disabled={!imageData}
              aria-pressed={activeTool === 'Eraser'}
            >
              Highlight Eraser
            </button>
          )}

          <button onClick={() => mapRef.current?.undo()} disabled={!imageData}>
            Undo
          </button>

          <button onClick={() => mapRef.current?.redo()} disabled={!imageData}>
            Redo
          </button>

          <button
            onClick={resetImageChanges}
            disabled={!imageData}
            title="Restore display defaults and remove all annotations and highlights. Imported images and label classes are kept."
          >
            Reset Image
          </button>

          {isVerificationPage ? (
            <>
              <button onClick={onOpenAnalysis}>
                Analysis
              </button>
              <button onClick={onBackToTraining}>
                Return to Main Project
              </button>
            </>
          ) : (
            <button onClick={onOpenVerification}>
              Verification Tool
            </button>
          )}
        </div>
      )}

      {isAnalysisPage ? (
        <main className="analysis-page">
          <h2>Project Analysis</h2>
          <p className="analysis-intro">
            Review prediction metrics and performance for each label class.
          </p>

          <div className="analysis-grid">
            <section className="analysis-card analysis-card-wide">
              <h3>Overall performance</h3>
              <div className="metric-grid">
                <div className="metric-tile"><span>Overall accuracy</span><strong>NA</strong></div>
                <div className="metric-tile"><span>Correct predictions</span><strong>NA</strong></div>
                <div className="metric-tile"><span>Incorrect predictions</span><strong>NA</strong></div>
                <div className="metric-tile"><span>Macro F1 score</span><strong>NA</strong></div>
              </div>
            </section>

            <section className="analysis-card analysis-card-wide">
              <div className="analysis-card-heading">
                <div>
                  <h3>Class performance</h3>
                  <p>Precision, recall, and F1 score for each label class.</p>
                </div>
                <span className="analysis-count">{labelClasses.length} {labelClasses.length === 1 ? 'class' : 'classes'}</span>
              </div>
              <div className="analysis-table-wrap">
                <table className="analysis-table">
                  <thead><tr><th scope="col">Class</th><th scope="col">Precision</th><th scope="col">Recall</th><th scope="col">F1 score</th></tr></thead>
                  <tbody>
                    {labelClasses.length ? labelClasses.map(labelClass => (
                      <tr key={labelClass.id}><th scope="row">{labelClass.name}</th><td>NA</td><td>NA</td><td>NA</td></tr>
                    )) : <tr><td className="analysis-empty-row" colSpan="4">Add label classes in the project or verification page to see them here.</td></tr>}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="analysis-card analysis-card-wide">
              <div className="analysis-card-heading">
                <div>
                  <h3>Confusion matrix</h3>
                  <p>Rows show actual classes; columns show predicted classes.</p>
                </div>
              </div>
              {labelClasses.length ? (
                <div className="confusion-matrix-wrap">
                  <table className="confusion-matrix">
                    <thead><tr><th className="matrix-corner" scope="col">Actual / Predicted</th>{labelClasses.map(labelClass => <th key={labelClass.id} scope="col">{labelClass.name}</th>)}</tr></thead>
                    <tbody>{labelClasses.map(actualClass => (
                      <tr key={actualClass.id}>
                        <th scope="row">{actualClass.name}</th>
                        {labelClasses.map(predictedClass => <td key={predictedClass.id} aria-label={`${actualClass.name} predicted as ${predictedClass.name}`}>—</td>)}
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              ) : <p className="analysis-empty-note">Add label classes to create the confusion matrix axes.</p>}
            </section>
          </div>
        </main>
      ) : (
        <>
          <div className="workspace-content">
            <aside className="workspace-left">
              <LabelPanel classes={labelClasses} setClasses={setLabelClasses} />

              <section className="image-info">
                <h3>Image Information</h3>

                {imageData ? (
                  <dl className="image-info-list">
                    <div className="image-info-file">
                      <dt>File</dt>
                      <dd title={imageData.filename}>{imageData.filename}</dd>
                    </div>

                    <div>
                      <dt>Dimensions</dt>
                      <dd>{imageData.width} × {imageData.height} px</dd>
                    </div>

                    <div>
                      <dt>Bands</dt>
                      <dd>{imageData.bands}</dd>
                    </div>

                    <div>
                      <dt>Data type</dt>
                      <dd>{imageData.data_type?.join(', ') || '—'}</dd>
                    </div>

                    <div>
                      <dt>Resolution</dt>
                      <dd>{imageData.resolution?.join(' × ') || '—'}</dd>
                    </div>

                    <div>
                      <dt>CRS</dt>
                      <dd title={imageData.crs}>{imageData.crs || '—'}</dd>
                    </div>
                  </dl>
                ) : (
                  <p className="image-info-empty">No image loaded</p>
                )}
              </section>

              <BandPanel
                imageData={imageData}
                bandSelection={bandSelection}
                onBandChange={changeBand}
                bandStrengths={bandStrengths}
                onStrengthChange={changeBandStrengths}
              />
              {isVerificationPage && overlayData && (
                <div className="overlay-opacity-control">
                  <label htmlFor="overlay-opacity">Overlay opacity: {Math.round(overlayOpacity * 100)}%</label>
                  <input
                    id="overlay-opacity"
                    type="range"
                    min="0"
                    max="1"
                    step="0.01"
                    value={overlayOpacity}
                    onChange={event => setOverlayOpacity(Number(event.target.value))}
                  />
                </div>
              )}

            </aside>

            <main className="workspace-viewer" style={{ position: 'relative' }}>
              {loadingProjectAssets || uploading ? (
                <p>Loading image...</p>
              ) : imageData ? (
                <MapComponent
                  key={mapResetKey}
                  ref={mapRef}
                  imageData={imageData}
                  overlayData={isVerificationPage ? overlayData : null}
                  overlayVisible={overlayVisible}
                  overlayOpacity={overlayOpacity}
                  hueInverted={isVerificationPage && hueInverted}
                  edgeDetected={isVerificationPage && edgeDetected}
                  activeTool={activeTool}
                  bandSelection={bandSelection}
                  bandStrengths={bandStrengths}
                  highlightLayers={highlightLayers}
                  activeHighlightId={activeHighlightId}
                  highlightSize={highlightSize}
                />
              ) : (
                <p>No TIFF image imported</p>
              )}
              {imageData && !uploading && activeTool === 'Highlighter' && (
                <HighlighterPanel
                  layers={highlightLayers}
                  activeId={activeHighlightId}
                  size={highlightSize}
                  onSelectLayer={setActiveHighlightId}
                  onChangeLayer={updateHighlightLayer}
                  onChangeSize={setHighlightSize}
                />
              )}
            </main>

            <aside className="workspace-right">
              <h3>Selected Point</h3>
              <p>X: —</p>
              <p>Y: —</p>

              <h3>Labeled Points</h3>
              <p>No labels created</p>
            </aside>
          </div>

          <footer className="workspace-status">
            <span>Zoom: OpenLayers</span>

            <span>
              {isVerificationPage && edgeDetected
                ? 'Display: Edge detection'
                : activeTool
                  ? `Tool: ${activeTool}`
                  : 'Tool: Navigate'}
            </span>

            <span>
              {isVerificationPage && hueInverted && Number(imageData?.bands) < 3
                ? 'Grayscale image: tonal inversion (no hue channel)'
                : (imageData?.crs || 'No projection')}
            </span>
          </footer>
        </>
      )}
    </div>
  )
}

export default TrainingWorkspace
