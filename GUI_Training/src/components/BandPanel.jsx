

// Color channel key-value map
// Defines the three display channels controlled by the RGB band panel.
const CHANNELS = [
  { key: 'r', label: 'R' },
  { key: 'g', label: 'G' },
  { key: 'b', label: 'B' }
]

// bandSelection: which bands are associate with what channels ex: { r: 1, g: 2, b: 3 }
// Renders band selectors and intensity sliders; changes are sent to the parent.
function BandPanel({ imageData, bandSelection, onBandChange, bandStrengths, onStrengthChange }) {
  return (
    <div className="band-panel">
      <h3>Bands</h3>
      {CHANNELS.map(channel => (
        <div key={channel.key}>
          <b>{channel.label}:</b>
          <select
            value={bandSelection[channel.key]}
            disabled={!imageData}
            onChange={e => onBandChange(channel.key, Number(e.target.value))}
          >
            {imageData?.band_names.map((band_name, index) => (
              <option key={index} value={index + 1}>
                {band_name}
              </option>
            ))}
          </select>
          <div className="slidecontainer">
            <input
              type="range"
              min="-100" max="100"
              value={bandStrengths[channel.key]}
              className="slider"
              disabled= {!imageData}
              onChange={e => onStrengthChange(channel.key, Number(e.target.value))}>
            </input>
          </div>
        </div>
      ))}
    </div>
  )
}

export default BandPanel
