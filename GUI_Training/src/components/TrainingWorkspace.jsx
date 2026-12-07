import BandPanel from './BandPanel'
import LabelPanel from './LabelPanel'
import MapComponent from './MapComponent'
import HighlighterPanel, {
  DEFAULT_HIGHLIGHT_LAYERS,
  DEFAULT_HIGHLIGHT_SIZE
} from './HighlighterPanel'
import { useEffect, useRef, useState } from 'react'

// Choose default RGB band numbers.
function defaultBandSelection(bandCount) {
  // Defaults mirror the common RGB rendering order while remaining safe for fewer-band rasters.
  const count = Number(bandCount) || 1
  return {
    r: Math.min(3, count),
    g: Math.min(2, count),
    b: 1
  }
}

// Keep restored band selections within the available band count.
function validBandSelection(selection, bandCount) {
  const count = Number(bandCount) || 1
  const defaults = defaultBandSelection(count)

  return Object.fromEntries(
    Object.keys(defaults).map(channel => {
      const band = Number(selection?.[channel])

      return [
        channel,
        Number.isInteger(band)
          ? Math.min(Math.max(band, 1), count)
          : defaults[channel]
      ]
    })
  )
}

// Validate restored band intensity values.
function validBandStrengths(strengths) {
  return Object.fromEntries(
    ['r', 'g', 'b'].map(channel => {
      const strength = Number(strengths?.[channel])

      return [
        channel,
        Number.isFinite(strength)
          ? Math.min(Math.max(strength, -100), 100)
          : 0
      ]
    })
  )
}

function TrainingWorkspace({
  project,
  page = 'training',
  onBack,
  onOpenVerification,
  onOpenAnalysis,
  onBackToVerification,
  onBackToTraining
}) {
    // Main image and overlay state
  const [imageData, setImageData] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [loadingProjectAssets, setLoadingProjectAssets] = useState(true)
  const [overlayUploading, setOverlayUploading] = useState(false)
  const [overlayData, setOverlayData] = useState(null)
  const [overlayVisible, setOverlayVisible] = useState(true)
  const [overlayOpacity, setOverlayOpacity] = useState(0.5)

  // Map interactions and image manipulation
  const [activeTool, setActiveTool] = useState(null)
  const [hueInverted, setHueInverted] = useState(false)
  const [edgeDetected, setEdgeDetected] = useState(false)
  const [bandSelection, setBandSelection] = useState(defaultBandSelection(1))
  const [bandStrengths, setBandStrengths] = useState({ r: 0, g: 0, b: 0 })
  const [mapResetKey, setMapResetKey] = useState(0)

  // Labels and annotations
  const [labelClasses, setLabelClasses] = useState([])
  const [selectedLabelId, setSelectedLabelId] = useState(null)
  const [annotations, setAnnotations] = useState([])
  const [selectedAnnotationId, setSelectedAnnotationId] = useState(null)

  useEffect(() => {
    setSelectedLabelId(null)
  }, [project?.id])

  // Highlighting
  const [highlightLayers, setHighlightLayers] = useState(DEFAULT_HIGHLIGHT_LAYERS)
  const [activeHighlightId, setActiveHighlightId] = useState(
    DEFAULT_HIGHLIGHT_LAYERS[0].id
  )
  const [highlightSize, setHighlightSize] = useState(DEFAULT_HIGHLIGHT_SIZE)

  // Project loading and persistence
  const [projectLoaded, setProjectLoaded] = useState(false)
  const [projectLoadError, setProjectLoadError] = useState('')
  const [saveStatus, setSaveStatus] = useState('loading')
  const [projectActionError, setProjectActionError] = useState('')

  const saveQueueRef = useRef(Promise.resolve())
  const saveSequenceRef = useRef(0)
  const skipNextSaveRef = useRef(false)

  // ML training
  const [training, setTraining] = useState(false)
  const [trainingResult, setTrainingResult] = useState(null)
  const [predicting, setPredicting] = useState(false);
  const [predictionResult, setPredictionResult] = useState(null);
  const [analysisData, setAnalysisData] = useState(null)
  const [analysisLoading, setAnalysisLoading] = useState(false)
  const [analysisError, setAnalysisError] = useState(null)

  // Map and band settings references
  const mapRef = useRef(null)

  const bandSettingsRef = useRef({
    bandSelection: defaultBandSelection(1),
    bandStrengths: { r: 0, g: 0, b: 0 }
  })

  const projectSettingsLoaded = useRef(false)
  const settingsSaveTimer = useRef(null)

    // Coalesces visualization settings so rapid slider changes create one persisted update.
    function scheduleBandSettingsSave(bandSelectionValue, bandStrengthsValue) {
    const settings = {
      bandSelection: bandSelectionValue,
      bandStrengths: bandStrengthsValue
    }

    bandSettingsRef.current = settings

    if (!projectSettingsLoaded.current) return

    if (settingsSaveTimer.current) {
      clearTimeout(settingsSaveTimer.current)
    }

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
        setProjectActionError(error.message)
      }
    }, 250)
  }

    function updateHighlightLayer(id, changes) {
    setHighlightLayers(current =>
      current.map(layer =>
        layer.id === id
          ? { ...layer, ...changes }
          : layer
      )
    )
  }

  function deleteAnnotation(id) {
    if (!projectLoaded || !window.confirm('Delete this annotation permanently?')) return
    setAnnotations(previous => previous.filter(a => a.id !== id))
    setSelectedAnnotationId(previous => previous === id ? null : previous)
  }

  function deleteLabel(classId, subclassId = null) {
    if (!projectLoaded) return
    const parent = labelClasses.find(c => c.id === classId)
    if (!parent) return
    const target = subclassId === null ? parent : parent.subclasses.find(c => c.id === subclassId)
    if (!target) return
    const ids = new Set(subclassId === null
      ? [classId, ...parent.subclasses.map(c => c.id)] : [subclassId])
    const count = annotations.filter(a => ids.has(a.labelId)).length
    if (!window.confirm(`Delete ${target.name} and ${count} associated annotation(s) permanently?`)) return
    setActiveTool(null)
    setSelectedLabelId(previous => ids.has(previous) ? null : previous)
    setSelectedAnnotationId(previous => annotations.some(a => a.id === previous && ids.has(a.labelId)) ? null : previous)
    setAnnotations(previous => previous.filter(a => !ids.has(a.labelId)))
    setLabelClasses(previous => subclassId === null
      ? previous.filter(c => c.id !== classId)
      : previous.map(c => c.id === classId
        ? { ...c, subclasses: c.subclasses.filter(sub => sub.id !== subclassId) } : c))
  }

  const isAnalysisPage = page === 'analysis'
  const isVerificationPage = page === 'verification'

  // Retrieve evaluation results when the Analysis page is opened.
  useEffect(() => {
    if (!isAnalysisPage) return

    const controller = new AbortController()

    async function loadAnalysis() {
      setAnalysisLoading(true)
      setAnalysisError(null)
      setAnalysisData(null)

      try {
        const attemptId = predictionResult?.attemptId
          || trainingResult?.attemptId

        const query = attemptId
          ? `?attemptId=${encodeURIComponent(attemptId)}`
          : ''

        const response = await fetch(
          `/api/projects/${project.id}/analysis${query}`,
          { signal: controller.signal }
        )

        const data = await response.json()

        if (!response.ok) {
          throw new Error(data.error || 'Could not load analysis')
        }

        if (!controller.signal.aborted) {
          setAnalysisData(data)
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setAnalysisError(error.message)
        }
      } finally {
        if (!controller.signal.aborted) {
          setAnalysisLoading(false)
        }
      }
    }

    loadAnalysis()

    return () => controller.abort()
  }, [
    isAnalysisPage,
    project.id,
    trainingResult?.attemptId,
    predictionResult?.attemptId
  ])
    // Format unavailable metrics without treating them as zero.
  function formatMetric(value) {
    return Number.isFinite(value) ? value.toFixed(3) : 'NA'
  }

  function formatPercentage(value) {
    return Number.isFinite(value)
      ? `${(value * 100).toFixed(2)}%`
      : 'NA'
  }

  function formatCount(value) {
    return Number.isFinite(value)
      ? value.toLocaleString()
      : 'NA'
  }

  useEffect(() => {
    // Reset the map interaction when moving between project screens.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setActiveTool(null)
  }, [page])

  useEffect(() => {
    let cancelled = false
    const controller = new AbortController()

    // Restore project rasters, labels, annotations, and visualization settings.
    async function restoreAsset(asset) {
      if (!asset?.url) return asset

      const response = await fetch(asset.url, {
        signal: controller.signal
      })

      if (!response.ok) {
        throw new Error(`Failed to load ${asset.filename || 'saved TIFF'}`)
      }

      const blob = await response.blob()

      const file = new File(
        [blob],
        asset.filename || 'saved-image.tif',
        { type: blob.type || 'image/tiff' }
      )

      return { ...asset, file }
    }

    async function loadProjectState() {
      setProjectLoaded(false)
      setLoadingProjectAssets(true)
      setProjectLoadError('')
      setSaveStatus('loading')
      projectSettingsLoaded.current = false

      try {
        const [stateResponse, assetsResponse] = await Promise.all([
          fetch(`/api/projects/${project.id}/state`, {
            signal: controller.signal
          }),
          fetch(`/api/projects/${project.id}`, {
            signal: controller.signal
          })
        ])

        const state = await stateResponse.json()
        const savedProject = await assetsResponse.json()

        if (!stateResponse.ok) {
          throw new Error(state.error || 'Could not load project data')
        }

        if (!assetsResponse.ok) {
          throw new Error(savedProject.error || 'Could not load project assets')
        }

        const mainAsset = savedProject.assets?.main
          ? { ...state.image, ...savedProject.assets.main }
          : state.image

        const [mainImage, overlayImage] = await Promise.all([
          restoreAsset(mainAsset || null),
          restoreAsset(savedProject.assets?.overlay || null)
        ])

        if (cancelled) return

        const selection = validBandSelection(
          savedProject.settings?.bandSelection,
          mainImage?.bands
        )

        const strengths = validBandStrengths(
          savedProject.settings?.bandStrengths
        )

        bandSettingsRef.current = {
          bandSelection: selection,
          bandStrengths: strengths
        }

        setBandSelection(selection)
        setBandStrengths(strengths)

        setImageData(mainImage)
        setOverlayData(overlayImage)

        skipNextSaveRef.current = true

        setAnnotations(state.annotations || [])
        setLabelClasses(state.labelClasses || [])

        projectSettingsLoaded.current = true
        setProjectLoaded(true)
        setSaveStatus('saved')

      } catch (error) {
        if (cancelled) return

        setProjectLoadError(error.message)
        setSaveStatus('error')

      } finally {
        if (!cancelled) {
          setLoadingProjectAssets(false)
        }
      }
    }

    loadProjectState()

    return () => {
      cancelled = true
      controller.abort()
      projectSettingsLoaded.current = false
    }
  }, [project.id])

  useEffect(() => {
    if (!projectLoaded) return
    if (skipNextSaveRef.current) {
      skipNextSaveRef.current = false
      return
    }

    const sequence = ++saveSequenceRef.current
    setSaveStatus('saving')
    const timer = window.setTimeout(() => {
      const save = saveQueueRef.current.catch(() => {}).then(async () => {
        const response = await fetch(`/api/projects/${project.id}/state`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ annotations, labelClasses })
        })
        const result = await response.json()
        if (!response.ok) throw new Error(result.error || 'Could not save project data')
      })
      saveQueueRef.current = save
      save.then(() => {
        if (sequence === saveSequenceRef.current) {
          setSaveStatus('saved')
          setProjectActionError('')
        }
      }).catch(error => {
        if (sequence === saveSequenceRef.current) {
          setSaveStatus('error')
          setProjectActionError(error.message)
        }
      })
    }, 350)

    return () => window.clearTimeout(timer)
  }, [annotations, labelClasses, project.id, projectLoaded])

    async function handleImageUpload(event) {
    const file = event.target.files[0]
    if (!file) return

    if (imageData && !window.confirm(
      'Replacing this TIFF will clear annotations because their coordinates belong to the current image. Continue?'
    )) {
      event.target.value = ''
      return
    }

    const formData = new FormData()
    formData.append('file', file)
    formData.append('project_id', project.id)
    formData.append('role', 'main')

    if (imageData) formData.append('replace_image', 'true')

    setUploading(true)
    setProjectActionError('')

    try {
      const response = await fetch('/api/upload-tiff', {
        method: 'POST',
        body: formData
      })

      const data = await response.json()

      if (!response.ok) {
        throw new Error(data.error || 'Upload failed')
      }

      setImageData({ ...data, file })

      // Clear annotations associated with the previous image.
      setAnnotations([])
      setSelectedAnnotationId(null)
      setTrainingResult(null)

      // Reset band settings.
      const selection = defaultBandSelection(data.bands)
      const strengths = { r: 0, g: 0, b: 0 }

      setBandSelection(selection)
      setBandStrengths(strengths)
      scheduleBandSettingsSave(selection, strengths)

      // Reset visualization controls.
      setHueInverted(false)
      setEdgeDetected(false)
      setActiveTool(null)
      setOverlayVisible(false)
      setOverlayOpacity(0.5)

    } catch (error) {
      setProjectActionError(error.message)
    } finally {
      setUploading(false)
      event.target.value = ''
    }
  }

  async function handleOverlayUpload(event) {
    const file = event.target.files?.[0]
    if (!file) return

    const formData = new FormData()
    formData.append('file', file)
    formData.append('project_id', project.id)
    formData.append('role', 'overlay')

    setOverlayUploading(true)
    setProjectActionError('')

    try {
      const response = await fetch('/api/upload-tiff', {
        method: 'POST',
        body: formData
      })

      const data = await response.json()

      if (!response.ok) {
        throw new Error(data.error || 'Overlay upload failed')
      }

      setOverlayData({ ...data, file })
      setOverlayVisible(true)
      setOverlayOpacity(0.5)
      setEdgeDetected(false)

    } catch (error) {
      setProjectActionError(error.message)
    } finally {
      setOverlayUploading(false)
      event.target.value = ''
    }
  }

  function toggleHue() {
    setHueInverted(current => !current)
  }

  function toggleEdgeDetection() {
    setEdgeDetected(current => !current)
  }

  function changeBand(channel, bandNumber) {
    const selection = {
      ...bandSettingsRef.current.bandSelection,
      [channel]: Number(bandNumber)
    }

    setBandSelection(selection)

    scheduleBandSettingsSave(
      selection,
      bandSettingsRef.current.bandStrengths
    )
  }

  function changeBandStrengths(channel, strength) {
    const strengths = {
      ...bandSettingsRef.current.bandStrengths,
      [channel]: Number(strength)
    }

    setBandStrengths(strengths)

    scheduleBandSettingsSave(
      bandSettingsRef.current.bandSelection,
      strengths
    )
  }

  function resetImageChanges() {
    const confirmed = window.confirm(
      'Reset band and display settings and remove all annotations and highlights? Imported images and label classes will be kept.'
    )

    if (!confirmed || !projectLoaded) return

    const selection = defaultBandSelection(imageData?.bands)
    const strengths = { r: 0, g: 0, b: 0 }

    setBandSelection(selection)
    setBandStrengths(strengths)
    scheduleBandSettingsSave(selection, strengths)

    // Clear persisted annotations.
    setAnnotations([])
    setSelectedAnnotationId(null)
    setTrainingResult(null)

    // Reset highlighting.
    setHighlightLayers(
      DEFAULT_HIGHLIGHT_LAYERS.map(layer => ({ ...layer }))
    )
    setActiveHighlightId(DEFAULT_HIGHLIGHT_LAYERS[0].id)
    setHighlightSize(DEFAULT_HIGHLIGHT_SIZE)

    // Reset visualization.
    setActiveTool(null)
    setHueInverted(false)
    setEdgeDetected(false)
    setOverlayVisible(false)
    setOverlayOpacity(0.5)
    setMapResetKey(key => key + 1)
  }

  const selectedAnnotation = annotations.find(
    annotation => annotation.id === selectedAnnotationId
  )

  async function handleTrain() {
    if (training) return

    if (saveStatus !== 'saved') {
      setProjectActionError(
        'Please wait until all changes are saved before training.'
      )
      return
    }

    setTraining(true)
    setTrainingResult(null)
    setProjectActionError(null)

    try {
      const response = await fetch(
        `/api/projects/${project.id}/train`,
        {
          method: 'POST'
        }
      )

      const data = await response.json()

      if (!response.ok) {
        throw new Error(data.error || 'Model training failed')
      }

      setTrainingResult(data)

      console.log('Training completed:', data)

    } catch (error) {
      console.error('Training error:', error)
      setProjectActionError(error.message)

    } finally {
      setTraining(false)
    }
  }
const handlePredict = async () => {
    if (
        !trainingResult?.attemptId ||
        predicting ||
        training
    ) return;

    setPredicting(true);
    setPredictionResult(null);
    setProjectActionError(null);

    try {
        const response = await fetch(
            `/api/projects/${project.id}/predict`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    attemptId: trainingResult.attemptId
                })
            }
        );

        const data = await response.json();

        if (!response.ok) {
            throw new Error(
                data.error || "Prediction failed"
            );
        }

        // Retrieve the generated classification TIFF
        const overlayResponse = await fetch(data.overlay.url);

        if (!overlayResponse.ok) {
            throw new Error("Could not retrieve prediction overlay");
        }

        const blob = await overlayResponse.blob();

        const file = new File(
            [blob],
            data.overlay.filename,
            { type: "image/tiff" }
        );

        // Automatically load the generated overlay
        setOverlayData({
            ...data.overlay,
            file
        });

        setOverlayVisible(true);
        setOverlayOpacity(0.5);
        setEdgeDetected(false);
        setPredictionResult(data);

    } catch (error) {
        setProjectActionError(error.message);
    } finally {
        setPredicting(false);
    }
};
  return (
    <div className="training-workspace">
      <header className="workspace-header">
        <h2>
          {project.name}
          {isVerificationPage ? ' — Verification' : isAnalysisPage ? ' — Analysis' : ''}
        </h2>

        <span className={`save-status save-status-${saveStatus}`} role="status">
          {saveStatus === 'saved' ? 'All changes saved' : saveStatus === 'saving' ? 'Saving…' : saveStatus === 'error' ? 'Save/load error' : 'Loading project…'}
        </span>
        {training && (
          <span role="status">
            Training...
          </span>
        )}

        {trainingResult && !training && (
          <span role="status">
            Training completed successfully
          </span>
        )}

        {predicting && (
            <span>Classifying image pixels. Please wait...</span>
        )}

        {predictionResult && !predicting && (
            <span>Classification completed successfully.</span>
        )}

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
            {uploading ? 'Uploading...' : 'Import TIFF'}
            <input
              type="file"
              accept=".tif,.tiff"
              onChange={handleImageUpload}
              disabled={!projectLoaded || uploading || training}
              style={{ display: 'none' }}
            />
          </label>

          {isVerificationPage && (
            <label className="import-button">
              {overlayUploading ? 'Uploading...' : 'Import Overlay TIFF'}
              <input
                type="file"
                accept=".tif,.tiff"
                onChange={handleOverlayUpload}
                disabled={!projectLoaded || overlayUploading}
                style={{ display: 'none' }}
              />
            </label>
          )}

          {!isVerificationPage && (
            <button
              className={activeTool === 'Point' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Point' ? null : 'Point')}
              disabled={!imageData || !projectLoaded || training}
              aria-pressed={activeTool === 'Point'}
            >
              Point
            </button>
          )}

          {isVerificationPage ? (
            <button
              className={edgeDetected ? 'tool-active' : ''}
              onClick={toggleEdgeDetection}
              disabled={!overlayData || !projectLoaded}
              aria-pressed={edgeDetected}
              title="Toggle full-resolution class-boundary edge detection"
            >
              Edge
            </button>
          ) : (
            <button
              className={activeTool === 'Line' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Line' ? null : 'Line')}
              disabled={!imageData || !projectLoaded || training}
              aria-pressed={activeTool === 'Line'}
            >
              Line
            </button>
          )}

          {isVerificationPage && (
            <>
              <button
                onClick={toggleHue}
                disabled={!imageData || !projectLoaded}
                className={hueInverted ? 'tool-active' : ''}
                aria-pressed={hueInverted}
              >
                Color
              </button>

              <button
                onClick={() => setOverlayVisible(value => !value)}
                disabled={!overlayData || !projectLoaded}
                aria-pressed={overlayVisible}
              >
                {overlayVisible ? 'Hide Overlay' : 'Show Overlay'}
              </button>
            </>
          )}

          {!isVerificationPage && (
            <button
              className={activeTool === 'Polygon' ? 'tool-active' : ''}
              onClick={() => setActiveTool(current => current === 'Polygon' ? null : 'Polygon')}
              disabled={!imageData || !projectLoaded || training}
              aria-pressed={activeTool === 'Polygon'}
            >
              Polygon
            </button>
          )}

          {isVerificationPage && (
            <>
              <button
                className={activeTool === 'Highlighter' ? 'tool-active' : ''}
                onClick={() => setActiveTool(current => current === 'Highlighter' ? null : 'Highlighter')}
                disabled={!imageData || !projectLoaded}
                aria-pressed={activeTool === 'Highlighter'}
              >
                Highlighter
              </button>

              <button
                className={activeTool === 'Eraser' ? 'tool-active' : ''}
                onClick={() => setActiveTool(current => current === 'Eraser' ? null : 'Eraser')}
                disabled={!imageData || !projectLoaded}
                aria-pressed={activeTool === 'Eraser'}
              >
                Highlight Eraser
              </button>
            </>
          )}

          <button
            onClick={() => mapRef.current?.undo()}
            disabled={!imageData || !projectLoaded || training}
          >
            Undo
          </button>

          <button
            onClick={() => mapRef.current?.redo()}
            disabled={!imageData || !projectLoaded || training}
          >
            Redo
          </button>

          <button
            onClick={resetImageChanges}
            disabled={!imageData || !projectLoaded || training}
            title="Restore display defaults and remove annotations and highlights"
          >
            Reset Image
          </button>

          {!isVerificationPage && (
            <button
              onClick={handleTrain}
              disabled={
                training ||
                uploading ||
                !projectLoaded ||
                !imageData ||
                annotations.length === 0 ||
                saveStatus !== 'saved'
              }
            >
              {training ? 'Training...' : 'Train Model'}
            </button>
          )}
          {isVerificationPage && (
              <button
                  onClick={handlePredict}
                  disabled={
                      !projectLoaded ||
                      !imageData ||
                      !trainingResult?.attemptId ||
                      training ||
                      predicting ||
                      uploading ||
                      overlayUploading
                  }
              >
                  {predicting ? "Applying Model..." : "Apply Model"}
              </button>
          )}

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
            <button
              onClick={onOpenVerification}
              disabled={training}
            >
              Verification Tool
            </button>
          )}
        </div>
      )}
      {projectLoadError && <p className="project-error" role="alert">{projectLoadError}</p>}
      {projectActionError && <p className="project-error" role="alert">{projectActionError}</p>}

      {isAnalysisPage ? (

        <main className="analysis-page">
          <h2>Project Analysis</h2>

          <p className="analysis-intro">
            Review model performance on held-out labeled test samples.
          </p>

          {analysisLoading ? (
            <p>Loading analysis results...</p>
          ) : analysisError ? (
            <p className="analysis-empty-note">{analysisError}</p>
          ) : analysisData ? (
            <div className="analysis-grid">

              {/* Overall evaluation metrics */}
              <section className="analysis-card analysis-card-wide">
                <h3>Overall performance</h3>

                <div className="metric-grid">
                  <div className="metric-tile">
                    <span>Overall accuracy</span>
                    <strong>
                      {formatPercentage(analysisData.accuracy)}
                    </strong>
                  </div>

                  <div className="metric-tile">
                    <span>Correct predictions</span>
                    <strong>
                      {formatCount(analysisData.correct)}
                    </strong>
                  </div>

                  <div className="metric-tile">
                    <span>Incorrect predictions</span>
                    <strong>
                      {formatCount(analysisData.incorrect)}
                    </strong>
                  </div>

                  <div className="metric-tile">
                    <span>Macro F1 score</span>
                    <strong>
                      {formatMetric(analysisData.macroF1)}
                    </strong>
                  </div>

                  <div className="metric-tile">
                    <span>Balanced accuracy</span>
                    <strong>
                      {formatPercentage(analysisData.balancedAccuracy)}
                    </strong>
                  </div>

                  <div className="metric-tile">
                    <span>Test samples</span>
                    <strong>
                      {formatCount(analysisData.total)}
                    </strong>
                  </div>
                </div>

                {analysisData.classPerformance.some(
                  item => item.support === 0
                ) && (
                  <p className="analysis-empty-note">
                    Some classes have no test samples.
                    The reported metrics may not represent
                    performance across all trained classes.
                  </p>
                )}
              </section>

              {/* Per-class evaluation metrics */}
              <section className="analysis-card analysis-card-wide">
                <div className="analysis-card-heading">
                  <div>
                    <h3>Class performance</h3>
                    <p>
                      Precision, recall, F1 score, and test sample
                      count for each trained class.
                    </p>
                  </div>

                  <span className="analysis-count">
                    {analysisData.classes.length} classes
                  </span>
                </div>

                <div className="analysis-table-wrap">
                  <table className="analysis-table">
                    <thead>
                      <tr>
                        <th scope="col">Class</th>
                        <th scope="col">Precision</th>
                        <th scope="col">Recall</th>
                        <th scope="col">F1 score</th>
                        <th scope="col">Support</th>
                      </tr>
                    </thead>

                    <tbody>
                      {analysisData.classPerformance.map(item => (
                        <tr key={item.id}>
                          <th scope="row">{item.name}</th>
                          <td>{formatMetric(item.precision)}</td>
                          <td>{formatMetric(item.recall)}</td>
                          <td>{formatMetric(item.f1)}</td>
                          <td>{formatCount(item.support)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              {/* Confusion matrix using the saved training labels */}
              <section className="analysis-card analysis-card-wide">
                <div className="analysis-card-heading">
                  <div>
                    <h3>Confusion matrix</h3>
                    <p>
                      Rows show actual classes;
                      columns show predicted classes.
                    </p>
                  </div>
                </div>

                <div className="confusion-matrix-wrap">
                  <table className="confusion-matrix">
                    <thead>
                      <tr>
                        <th className="matrix-corner" scope="col">
                          Actual / Predicted
                        </th>

                        {analysisData.classes.map(item => (
                          <th key={item.id} scope="col">
                            {item.name}
                          </th>
                        ))}
                      </tr>
                    </thead>

                    <tbody>
                      {analysisData.classes.map(actualClass => (
                        <tr key={actualClass.id}>
                          <th scope="row">
                            {actualClass.name}
                          </th>

                          {analysisData.classes.map(predictedClass => (
                            <td
                              key={predictedClass.id}
                              aria-label={
                                `${actualClass.name} predicted as ${predictedClass.name}`
                              }
                            >
                              {formatCount(
                                analysisData.confusionMatrix
                                  [actualClass.name]
                                  ?.[predictedClass.name] ?? 0
                              )}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

            </div>
          ) : (
            <p className="analysis-empty-note">
              Train a model to view analysis results.
            </p>
          )}
        </main>

      ) : (
        <>
          <div className="workspace-content">
            <aside className="workspace-left">
              <LabelPanel classes={labelClasses} setClasses={setLabelClasses} disabled={!projectLoaded}
                selectedLabelId={selectedLabelId} setSelectedLabelId={setSelectedLabelId}
                annotations={annotations} selectedAnnotationId={selectedAnnotationId}
                setSelectedAnnotationId={setSelectedAnnotationId}
                onDeleteLabel={deleteLabel} onDeleteAnnotation={deleteAnnotation} />
              {!selectedLabelId && <p>Select a label before drawing.</p>}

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
                  <label htmlFor="overlay-opacity">
                    Overlay opacity: {Math.round(overlayOpacity * 100)}%
                  </label>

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

            <main
              className="workspace-viewer"
              style={{ position: 'relative' }}
            >
              {projectLoadError ? (
                <p>Project data could not be loaded.</p>
              ) : !projectLoaded || loadingProjectAssets ? (
                <p>Loading project data...</p>
              ) : uploading ? (
                <p>Loading TIFF image...</p>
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

                  activeTool={training ? null : activeTool}

                  bandSelection={bandSelection}
                  bandStrengths={bandStrengths}

                  highlightLayers={highlightLayers}
                  activeHighlightId={activeHighlightId}
                  highlightSize={highlightSize}

                  selectedLabelId={selectedLabelId}
                  labelClasses={labelClasses}
                  annotations={annotations}
                  onAnnotationsChange={setAnnotations}
                  selectedAnnotationId={selectedAnnotationId}
                  onSelectedAnnotationChange={setSelectedAnnotationId}
                />
              ) : (
                <p>No TIFF image imported</p>
              )}

              {isVerificationPage &&
                projectLoaded &&
                imageData &&
                !uploading &&
                activeTool === 'Highlighter' && (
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
              <h3>Selected Annotation</h3>
              {selectedAnnotation ? (
                <>
                  <p>Type: {selectedAnnotation.type}</p>
                  {selectedAnnotation.type === 'Point' ? (
                    <>
                      <p>X: {selectedAnnotation.geometry.coordinates[0]}</p>
                      <p>Y: {selectedAnnotation.geometry.coordinates[1]}</p>
                    </>
                  ) : (
                    <pre className="annotation-coordinates">
                      {JSON.stringify(selectedAnnotation.geometry.coordinates, null, 2)}
                    </pre>
                  )}
                </>
              ) : (
                <p>Select a point, line, or polygon to see its details.</p>
              )}

              <h3>Annotations</h3>
              {annotations.length ? (
                <ul className="annotation-list">
                  {annotations.map(annotation => (
                    <li key={annotation.id}>
                      <button
                        type="button"
                        className={annotation.id === selectedAnnotationId ? 'annotation-selected' : ''}
                        aria-pressed={annotation.id === selectedAnnotationId}
                        onClick={() => setSelectedAnnotationId(annotation.id)}
                      >
                        {annotation.type} {annotation.id.slice(0, 8)}
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p>No annotations created</p>
              )}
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

            <span aria-live="polite">
              {saveStatus === 'saved' ? 'Saved' : saveStatus === 'saving' ? 'Saving…' : saveStatus === 'error' ? 'Save error' : 'Loading…'}
            </span>
          </footer>
        </>
      )}
    </div>
  )
}

export default TrainingWorkspace
