import { useState, useEffect } from "react";
import TrainingWorkspace from "./components/TrainingWorkspace";
import ProjectOrganizer from "./components/ProjectOrganizer";
import "./App.css";

// Main application shell: owns project selection and page navigation.
function App() {
  const [projects, setProjects] = useState([]);
  const [currentProject, setCurrentProject] = useState(null);
  const [currentPage, setCurrentPage] = useState("training");

  // Retrieve the saved project list from the Flask API.
  async function loadProjects() {
    try {
      const response = await fetch("/api/projects");
      if (!response.ok) throw new Error("Failed to load projects");
      const savedProjects = await response.json();
      setProjects(savedProjects);
    } catch (error) {
      console.error(error);
    }
  }

  // Load the project organizer list once when the application first opens.
  useEffect(() => {
    loadProjects();
  }, []);

  // Create a project on the backend, then open it in the workspace.
  async function createProject(name) {
    try {
      const response = await fetch("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name }),
      });
      if (!response.ok) throw new Error("Failed to create project");
      const newProject = await response.json();
      setProjects((previous) => [...previous, newProject]);
      setCurrentProject(newProject);
      setCurrentPage("training");
    } catch (error) {
      console.error(error);
      alert("Could not save project");
    }
  }

  // Select an existing project and show its training workspace.
  function openProject(project) {
    setCurrentProject(project);
    setCurrentPage("training");
  }

  // Show the organizer until a project is selected; then render its workspace.
  return (
    <>
      {currentProject === null ? (
        <ProjectOrganizer
          projects={projects}
          onCreateProject={createProject}
          onOpenProject={openProject}
        />
      ) : (
        <TrainingWorkspace
          project={currentProject}
          page={currentPage}
          onBack={() => {
            loadProjects();
            setCurrentProject(null);
            setCurrentPage("training");
          }}
          onOpenVerification={() => setCurrentPage("verification")}
          onOpenAnalysis={() => setCurrentPage("analysis")}
          onBackToVerification={() => setCurrentPage("verification")}
          onBackToTraining={() => setCurrentPage("training")}
        />
      )}
    </>
  );
}

export default App;
