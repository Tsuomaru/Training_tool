import { useState } from 'react'

function LabelPanel({ classes, setClasses, disabled = false, selectedLabelId,
  setSelectedLabelId, annotations = [], selectedAnnotationId, setSelectedAnnotationId,
  onDeleteLabel, onDeleteAnnotation }) {
  // Label and annotation controls share state with the map and persistence layer.
  function deleteButton(name, action) {
    return (
      <button
        type="button"
        disabled={disabled}
        title={`Delete ${name}`}
        aria-label={`Delete ${name}`}
        className="label-delete-button"
        onClick={action}
      >
        ✕
      </button>
    )
  }
  function renderAnnotations(labelId) {
    return annotations.filter(a => (a.labelId ?? null) === labelId).map(a => (
      <div key={a.id} style={{ paddingLeft: 16 }}>
        <button type="button" disabled={disabled} aria-pressed={a.id === selectedAnnotationId}
          onClick={() => setSelectedAnnotationId(a.id)}>
          {a.type} {a.id.slice(0, 8)}
        </button>
        {deleteButton(a.type, () => onDeleteAnnotation(a.id))}
      </div>
    ))
  }
  const [newClassName, setNewClassName] = useState('')
  const [newSubclassNames, setNewSubclassNames] = useState({})

  function addClass() {
    const name = newClassName.trim()
    if (!name) return

    setClasses(previous => [...previous, {
      id: crypto.randomUUID(),
      name,
      visible: true,
      expanded: true,
      subclasses: []
    }])
    setNewClassName('')
  }

  function addSubclass(classId) {
    const name = (newSubclassNames[classId] || '').trim()
    if (!name) return

    const subclass = { id: crypto.randomUUID(), name, visible: true }
    setClasses(previous => previous.map(labelClass =>
      labelClass.id === classId
        ? { ...labelClass, subclasses: [...labelClass.subclasses, subclass] }
        : labelClass
    ))
    setNewSubclassNames(previous => ({ ...previous, [classId]: '' }))
  }

  function toggleVisibility(classId, subclassId = null) {
    setClasses(previous => previous.map(labelClass => {
      if (labelClass.id !== classId) return labelClass
      if (subclassId === null) return { ...labelClass, visible: !labelClass.visible }
      return {
        ...labelClass,
        subclasses: labelClass.subclasses.map(subclass =>
          subclass.id === subclassId ? { ...subclass, visible: !subclass.visible } : subclass
        )
      }
    }))
  }

  function toggleExpanded(classId) {
    setClasses(previous => previous.map(labelClass =>
      labelClass.id === classId ? { ...labelClass, expanded: !labelClass.expanded } : labelClass
    ))
  }

  return (
    <section className="label-panel">
      <h3>Label Classes</h3>
      <form className="label-add-row" onSubmit={event => { event.preventDefault(); addClass() }}>
        <input
          aria-label="Class name"
          placeholder="New class name"
          value={newClassName}
          onChange={event => setNewClassName(event.target.value)}
          disabled={disabled}
        />
        <button type="submit" className="label-add-button" disabled={disabled}>Add</button>
      </form>

      {classes.length === 0 ? (
        <p className="label-empty">No classes yet</p>
      ) : (
        <ul className="label-class-list">
          {classes.map(labelClass => (
            <li className="label-class" key={labelClass.id}>
              <div className="label-class-heading">
                <button
                  type="button"
                  className="label-expand-button"
                  onClick={() => toggleExpanded(labelClass.id)}
                  aria-label={`${labelClass.expanded ? 'Collapse' : 'Expand'} ${labelClass.name}`}
                  aria-expanded={labelClass.expanded}
                  disabled={disabled}
                >{labelClass.expanded ? '▾' : '▸'}</button>
                <button type="button" disabled={disabled} aria-pressed={selectedLabelId === labelClass.id}
                  style={{ fontWeight: selectedLabelId === labelClass.id ? 'bold' : 'normal' }}
                  onClick={() => setSelectedLabelId(labelClass.id)}>{labelClass.name}</button>
                <input
                  className="label-visibility"
                  type="checkbox"
                  checked={labelClass.visible}
                  onChange={() => toggleVisibility(labelClass.id)}
                  aria-label={`Show ${labelClass.name}`}
                  disabled={disabled}
                />
                {deleteButton(labelClass.name, () => onDeleteLabel(labelClass.id))}
              </div>

              {labelClass.expanded && (
                <div className="label-subclasses">
                  {renderAnnotations(labelClass.id)}
                  {labelClass.subclasses.map(subclass => (
                    <div key={subclass.id}>
                    <div className="label-subclass">
                      <button type="button" disabled={disabled} aria-pressed={selectedLabelId === subclass.id}
                        style={{ fontWeight: selectedLabelId === subclass.id ? 'bold' : 'normal' }}
                        onClick={() => setSelectedLabelId(subclass.id)}>{subclass.name}</button>
                      <input
                        className="label-visibility"
                        type="checkbox"
                        checked={subclass.visible}
                        onChange={() => toggleVisibility(labelClass.id, subclass.id)}
                        aria-label={`Show ${subclass.name}`}
                        disabled={disabled}
                      />
                      {deleteButton(subclass.name, () => onDeleteLabel(labelClass.id, subclass.id))}
                    </div>
                    {renderAnnotations(subclass.id)}
                    </div>
                  ))}
                  <form className="label-subclass-add" onSubmit={event => { event.preventDefault(); addSubclass(labelClass.id) }}>
                    <input
                      aria-label={`Subclass name for ${labelClass.name}`}
                      placeholder="New subclass"
                      value={newSubclassNames[labelClass.id] || ''}
                      onChange={event => setNewSubclassNames(previous => ({
                        ...previous,
                        [labelClass.id]: event.target.value
                      }))}
                      disabled={disabled}
                    />
                    <button type="submit" disabled={disabled}>Add</button>
                  </form>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {annotations.some(a => a.labelId == null) && <div><h4>Unassigned annotations</h4>{renderAnnotations(null)}</div>}
    </section>
  )
}

export default LabelPanel
