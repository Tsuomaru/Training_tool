
import { useState } from 'react'

// Displays saved projects and the controls for creating or opening one.
function ProjectOrganizer({ projects, onCreateProject, onOpenProject }) {
  const [showForm, setShowForm] = useState(false)
  const [projectName, setProjectName] = useState('')
  const [search, setSearch] = useState('')

  // Keep the visible project list limited to names matching the search field.

  // Validate the entered name before asking the parent to create a project.
  function handleCreate() {
    if (projectName.trim() === '') {
      alert('Please enter a project name')
      return
    }

    onCreateProject(projectName.trim())
    setProjectName('')
    setShowForm(false)
  }

  const filteredProjects = projects.filter(project =>
    project.name.toLowerCase().includes(search.toLowerCase())
  )

  // Render the project controls, search field, and selectable project cards.
  return (
    <div className="organizer">
      <aside className="organizer-sidebar">
        <h2>Projects</h2>

        <button onClick={() => setShowForm(true)}>
          New Project
        </button>
        <button>Open Project</button>
        <button>Import Project</button>
      </aside>

      <main className="organizer-main">
        <h1>Image-based Learning Tool</h1>
      

        <input
          type="text"
          placeholder="Search projects..."
          value={search}
          onChange={event => setSearch(event.target.value)}
        />

        {showForm && (
          <div className="project-form">
            <h3>Create New Project</h3>

            <input
              type="text"
              placeholder="Project name"
              value={projectName}
              onChange={event => setProjectName(event.target.value)}
            />

            <button onClick={handleCreate}>Create</button>
            <button onClick={() => setShowForm(false)}>Cancel</button>
          </div>
        )}

        <div className="project-list-header">
        <strong>Projects</strong>
        <strong>Status</strong>
        </div>

        <div className="project-list">
          {filteredProjects.map(project => (
            
            <div
              className="project-item"
              key={project.id}
              onClick={() => onOpenProject(project)}
              role="button"
              tabIndex={0}
              onKeyDown={event => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault()
                  onOpenProject(project)
                }
              }}
            >
              {project.preview ? (
                <img className="project-thumbnail" src={project.preview} alt="" />
              ) : (
                <div className="project-thumbnail project-thumbnail-empty" aria-hidden="true">
                  TIFF
                </div>
              )}
              <strong>{project.name}</strong>
              <span>
                {project.status} {project.trainingAttempt}
              </span>
            </div>
          ))}

          {filteredProjects.length === 0 && (
            <p>No projects found.</p>
          )}
        </div>
      </main>
    </div>
  )
}

export default ProjectOrganizer
