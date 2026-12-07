
import { useState } from 'react'

function ProjectOrganizer({
  projects,
  onCreateProject,
  onOpenProject,
  user,
  onLogout
}) {
  // Project creation, filtering, and account menu state.
  const [showForm, setShowForm] = useState(false)
  const [projectName, setProjectName] = useState('')
  const [search, setSearch] = useState('')
  const [showProfile, setShowProfile] = useState(false)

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

        {/* Organizer header */}
        <div className="organizer-header">
          <h1>Image-based Learning Tool</h1>

          {/* User profile */}
          <div className="profile-container">
            <button
              className="profile-button"
              onClick={() => setShowProfile(!showProfile)}
            >
              <span className="profile-avatar">
                {user?.username?.charAt(0).toUpperCase() || '?'}
              </span>

              <span>
                {user?.username || 'Log In'}
              </span>

              <span>▾</span>
            </button>

            {showProfile && (
              <div className="profile-dropdown">
                <strong>
                  {user?.username || 'Log In'}
                </strong>

                <p>Personal Workspace</p>

                <hr />

                <button onClick={onLogout}>
                  Log out
                </button>
              </div>
            )}
          </div>
        </div>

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
            <button onClick={() => setShowForm(false)}>
              Cancel
            </button>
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
                <img
                  className="project-thumbnail"
                  src={project.preview}
                  alt=""
                />
              ) : (
                <div
                  className="project-thumbnail project-thumbnail-empty"
                  aria-hidden="true"
                >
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
