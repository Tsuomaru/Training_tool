
import BandPanel from './BandPanel'
import LabelPanel from './LabelPanel'
import MapComponent from './MapComponent'
import HighlighterPanel, {
  DEFAULT_HIGHLIGHT_LAYERS,
  DEFAULT_HIGHLIGHT_SIZE
} from './HighlighterPanel'
import { useEffect, useRef, useState } from 'react'

// ===== START: Analysis CSV processing =====
// Read the small confusion matrix provided by the ML team
function parseConfusionMatrix(csvText) {
  const rows = csvText.trim().split(/\r?\n/).map(line => line.split(',').map(value => value.trim()))
  const names = rows[0].slice(1).map(name => name.replace(/^pred_/, ''))
  const values = rows.slice(1).map(row => row.slice(1).map(Number))

  if (!names.length || values.length !== names.length ||
      values.some(row => row.length !== names.length || row.some(value => !Number.isFinite(value) || value < 0))) {
    throw new Error('Invalid confusion matrix data')
  }

  const total = values.flat().reduce((sum, value) => sum + value, 0)
  const correct = values.reduce((sum, row, index) => sum + row[index], 0)
  const classes = names.map((name, index) => {
    const truePositive = values[index][index]
    const actualTotal = values[index].reduce((sum, value) => sum + value, 0)
    const predictedTotal = values.reduce((sum, row) => sum + row[index], 0)
    const precision = predictedTotal ? truePositive / predictedTotal : 0
    const recall = actualTotal ? truePositive / actualTotal : 0
    const f1 = precision + recall ? 2 * precision * recall / (precision + recall) : 0
    return { name, precision, recall, f1 }
  })

  return { names, values, classes, total, correct, incorrect: total - correct,
    accuracy: total ? correct / total : 0,
    macroF1: classes.reduce((sum, item) => sum + item.f1, 0) / classes.length }
}

function formatPercent(value) {
  return `${(value * 100).toFixed(2)}%`
}

// ===== END: Analysis CSV processing =====

function defaultBandSelection(bandCount) {
  const count = Number(bandCount) || 1
  return { r: Math.min(3, count), g: Math.min(2, count), b: 1 }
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
  const [imageData, setImageData] = useState(null)
  const [modelMetrics, setModelMetrics] = useState(null)
  const [modelMetricsError, setModelMetricsError] = useState('')
  // ===== START: Verification prediction summary =====
  const [predictionSummary, setPredictionSummary] = useState(null)
  const [predictionSummaryError, setPredictionSummaryError] = useState('')
  // ===== END: Verification prediction summary =====
  const [uploading, setUploading] = useState(false)
  const [activeTool, setActiveTool] = useState(null)
  const [hueInverted, setHueInverted] = useState(false)
  const [edgeDetected, setEdgeDetected] = useState(false)
  const [bandSelection, setBandSelection] = useState(defaultBandSelection(1))
  const [bandStrengths, setBandStrengths] = useState( {r:0,g:0,b:0} )
  const [labelClasses, setLabelClasses] = useState([])
  const [highlightLayers, setHighlightLayers] = useState(DEFAULT_HIGHLIGHT_LAYERS)
  const [activeHighlightId, setActiveHighlightId] = useState(DEFAULT_HIGHLIGHT_LAYERS[0].id)
  const [highlightSize, setHighlightSize] = useState(DEFAULT_HIGHLIGHT_SIZE)

  const mapRef = useRef(null)

  function updateHighlightLayer(id, changes) {
    setHighlightLayers(current =>
      current.map(layer => (layer.id === id ? { ...layer, ...changes } : layer))
    )
  }

  const isAnalysisPage = page === 'analysis'
  const isVerificationPage = page === 'verification'

  // ===== START: Load Analysis CSV =====
  useEffect(() => {
    if (!isAnalysisPage) return undefined

    let cancelled = false
    // This file belongs to the model results for m_4309627_sw_14_030_20250728
    fetch('/model-data/m_4309627_sw_14_030_20250728_confusion_matrix.csv')
      .then(response => {
        if (!response.ok) throw new Error('Could not load the confusion matrix CSV')
        return response.text()
      })
      .then(csv => {
        if (!cancelled) {
          setModelMetrics(parseConfusionMatrix(csv))
          setModelMetricsError('')
        }
      })
      .catch(error => {
        if (!cancelled) setModelMetricsError(error.message)
      })

    return () => { cancelled = true }
  }, [isAnalysisPage])
  // ===== END: Load Analysis CSV =====

  // ===== START: Load Verification prediction summary =====
  useEffect(() => {
    if (!isVerificationPage || !imageData) return undefined

    let cancelled = false
    fetch('/api/prediction-summary')
      .then(async response => {
        const data = await response.json()
        if (!response.ok) throw new Error(data.error || 'Could not load model predictions')
        return data
      })
      .then(summary => {
        if (!Array.isArray(summary) || !summary.length ||
            summary.some(item => !item.name || !Number.isFinite(item.count))) {
          throw new Error('Invalid prediction summary')
        }
        if (!cancelled) {
          setPredictionSummary(summary)
          setPredictionSummaryError('')
        }
      })
      .catch(error => {
        if (!cancelled) {
          setPredictionSummary(null)
          setPredictionSummaryError(error.message)
        }
      })

    return () => { cancelled = true }
  }, [isVerificationPage, imageData])
  // ===== END: Load Verification prediction summary =====


  useEffect(() => {
    // Do not carry an active drawing interaction between screens.
    setActiveTool(null)
  }, [page])

  async function handleImageUpload(event) {
    const file = event.target.files[0]
    if (!file) return

    const formData = new FormData()
    formData.append('file', file)
    setUploading(true)

    try {
      const response = await fetch('/api/upload-tiff', {
        method: 'POST',
        body: formData
      })

      const data = await response.json()

      if (!response.ok) throw new Error(data.error || 'Upload failed')
      setImageData({ ...data, file: file }) // append reference to the file itself (should maybe add a url if it's being stored on the backend)
      setBandSelection(defaultBandSelection(data.bands))

      
      setHueInverted(false)
      setEdgeDetected(false)
      setActiveTool(null)
    } catch (error) {
      alert(error.message)
    } finally {
      setUploading(false)
      event.target.value = ''
    }
  }

  function toggleHue() {
    setHueInverted(current => !current)
  }

  function toggleEdgeDetection() {
    setEdgeDetected(current => !current)
  }

  // channel is 'r', 'g' or 'b'; bandNumber is 1-based
  function changeBand(channel, bandNumber) {
    setBandSelection(current => ({ ...current, [channel]: bandNumber }))
  }

  function changeBandStrengths(channel, strength) {
    setBandStrengths(current => ({ ...current, [channel]: strength }))
    // console.log("Strengths:",bandStrengths)
  }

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
              disabled={!imageData}
              aria-pressed={edgeDetected}
              title="Toggle Sobel edge detection on the image"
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
          {/* ===== START: Analysis page display ===== */}
          <h2>Project Analysis</h2>
          <p className="analysis-intro">
            Review prediction metrics and performance for each label class.
          </p>
          <p className="analysis-intro" style={{ fontSize: '12px' }}>
            Model results: m_4309627_sw_14_030_20250728 (confusion matrix CSV)
          </p>
          {modelMetricsError && <p role="alert">{modelMetricsError}</p>}

          <div className="analysis-grid">
            <section className="analysis-card analysis-card-wide">
              <h3>Overall performance</h3>
              <div className="metric-grid">
                <div className="metric-tile"><span>Overall accuracy</span><strong>{modelMetrics ? formatPercent(modelMetrics.accuracy) : 'NA'}</strong></div>
                <div className="metric-tile"><span>Correct predictions</span><strong>{modelMetrics ? modelMetrics.correct.toLocaleString() : 'NA'}</strong></div>
                <div className="metric-tile"><span>Incorrect predictions</span><strong>{modelMetrics ? modelMetrics.incorrect.toLocaleString() : 'NA'}</strong></div>
                <div className="metric-tile"><span>Macro F1 score</span><strong>{modelMetrics ? formatPercent(modelMetrics.macroF1) : 'NA'}</strong></div>
              </div>
              <p style={{ fontSize: '12px', color: '#666', marginTop: '10px' }}>
                Metrics calculated from the {modelMetrics ? modelMetrics.total.toLocaleString() : '—'} entries in the supplied confusion matrix, not all pixel predictions.
              </p>
            </section>

            <section className="analysis-card analysis-card-wide">
              <div className="analysis-card-heading">
                <div>
                  <h3>Class performance</h3>
                  <p>Precision, recall, and F1 score for each label class.</p>
                </div>
                <span className="analysis-count">{modelMetrics?.classes.length || 0} classes</span>
              </div>
              <div className="analysis-table-wrap">
                <table className="analysis-table">
                  <thead><tr><th scope="col">Class</th><th scope="col">Precision</th><th scope="col">Recall</th><th scope="col">F1 score</th></tr></thead>
                  <tbody>
                    {modelMetrics ? modelMetrics.classes.map(item => (
                      <tr key={item.name}>
                        <th scope="row">{item.name}</th>
                        <td>{formatPercent(item.precision)}</td>
                        <td>{formatPercent(item.recall)}</td>
                        <td>{formatPercent(item.f1)}</td>
                      </tr>
                    )) : <tr><td className="analysis-empty-row" colSpan="4">No model results loaded.</td></tr>}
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
              {modelMetrics ? (
                <div className="confusion-matrix-wrap">
                  <table className="confusion-matrix">
                    <thead><tr><th className="matrix-corner" scope="col">Actual / Predicted</th>{modelMetrics.names.map(name => <th key={name} scope="col">{name}</th>)}</tr></thead>
                    <tbody>{modelMetrics.names.map((actualName, rowIndex) => (
                      <tr key={actualName}>
                        <th scope="row">{actualName}</th>
                        {modelMetrics.names.map((predictedName, colIndex) => (
                          <td key={predictedName} aria-label={`${actualName} predicted as ${predictedName}`}>
                            {modelMetrics.values[rowIndex][colIndex].toLocaleString()}
                          </td>
                        ))}
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              ) : <p className="analysis-empty-note">No confusion matrix loaded.</p>}
            </section>
          </div>
          {/* ===== END: Analysis page display ===== */}
        </main>
      ) : (
        <>
          <div className="workspace-content">
            <aside className="workspace-left">
              {!isVerificationPage && <LabelPanel classes={labelClasses} setClasses={setLabelClasses} />}

              <section className="image-info">
                <h3>Image Information</h3>

                {imageData ? (
                  <div style={{ display: 'grid', gap: '10px' }}>
                    <div style={{ background: '#fff', border: '1px solid #e2e2e2', borderRadius: '6px', padding: '10px', minWidth: 0 }}>
                      <div style={{ color: '#666', fontSize: '11px', marginBottom: '5px' }}>Current image</div>
                      <div title={imageData.filename} style={{ fontSize: '12px', fontWeight: 600, overflowWrap: 'anywhere' }}>
                        {imageData.filename}
                      </div>
                    </div>

                    <dl style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: '7px', margin: 0 }}>
                      {[
                        ['Dimensions', `${Number(imageData.width).toLocaleString()} × ${Number(imageData.height).toLocaleString()} px`],
                        ['Bands', imageData.bands],
                        ['Resolution', imageData.resolution?.join(' × ') || '—'],
                        ['Projection', imageData.crs || '—']
                      ].map(([label, value]) => (
                        <div key={label} style={{ background: '#fff', border: '1px solid #e2e2e2', borderRadius: '6px', padding: '8px', minWidth: 0 }}>
                          <dt style={{ color: '#666', fontSize: '11px', marginBottom: '4px' }}>{label}</dt>
                          <dd style={{ margin: 0, fontSize: '12px', fontWeight: 600, overflowWrap: 'anywhere' }}>{value}</dd>
                        </div>
                      ))}
                    </dl>

                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px', fontSize: '12px' }}>
                      <span style={{ color: '#666' }}>Data type</span>
                      <span style={{ textAlign: 'right', overflowWrap: 'anywhere' }}>
                        {[...new Set(imageData.data_type || [])].join(', ') || '—'}
                      </span>
                    </div>
                  </div>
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
            </aside>

            <main className="workspace-viewer" style={{ position: 'relative' }}>
              {uploading ? (
                <p>Loading TIFF image...</p>
              ) : imageData ? (
                <MapComponent
                  ref={mapRef}
                  imageData={imageData}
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

              {/* ===== START: Verification prediction summary display ===== */}
              {isVerificationPage && imageData && (
                <section className="image-info" style={{ marginTop: '16px' }}>
                  <h3>Model Predictions</h3>
                  <p style={{ fontSize: '12px', overflowWrap: 'anywhere' }}>
                    Model: m_4309627_sw_14_030_20250728
                  </p>
                  {predictionSummaryError && <p role="alert">{predictionSummaryError}</p>}
                  {predictionSummary ? (
                    <>
                      <p style={{ fontSize: '12px' }}>
                        Total predicted pixels: <strong>{predictionSummary.reduce((sum, item) => sum + item.count, 0).toLocaleString()}</strong>
                      </p>
                      {predictionSummary.map(item => {
                        const total = predictionSummary.reduce((sum, row) => sum + row.count, 0)
                        return (
                          <div key={item.name} style={{ marginBottom: '12px', fontSize: '12px' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', gap: '6px' }}>
                              <strong>{item.name}</strong>
                              <span>{total ? formatPercent(item.count / total) : '0.00%'}</span>
                            </div>
                            <div style={{ height: '7px', background: '#e5e7eb', borderRadius: '4px', margin: '5px 0' }}>
                              <div style={{ width: `${total ? item.count / total * 100 : 0}%`, height: '100%', background: '#6488ac', borderRadius: '4px' }} />
                            </div>
                            <span>{item.count.toLocaleString()} predictions</span>
                          </div>
                        )
                      })}
                      <p style={{ fontSize: '11px', color: '#666' }}>
                        Counts from the supplied model prediction CSV. 
                      </p>
                    </>
                  ) : !predictionSummaryError ? <p>Loading predictions...</p> : null}
                </section>
              )}
              {/* ===== END: Verification prediction summary display ===== */}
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
