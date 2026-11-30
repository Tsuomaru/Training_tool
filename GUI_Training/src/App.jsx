
import { useState, useEffect } from "react";
import TrainingWorkspace from "./components/TrainingWorkspace";
import ProjectOrganizer from "./components/ProjectOrganizer";
import Login from "./components/Login";
import "./App.css";

function App() {
  const [projects, setProjects] = useState([]);
  const [currentProject, setCurrentProject] = useState(null);
  const [currentPage, setCurrentPage] = useState("training");

  // User authentication
  const [user, setUser] = useState(null);
  const [authLoading, setAuthLoading] = useState(true);

  // Check whether the user already has an active session
  useEffect(() => {
    async function checkSession() {
      try {
        const response = await fetch("/api/auth/session");

        if (response.ok) {
          const savedUser = await response.json();
          setUser(savedUser);
        }
      } catch (error) {
        console.error(error);
      } finally {
        setAuthLoading(false);
      }
    }

    checkSession();
  }, []);

  // Load projects belonging to the authenticated user
  useEffect(() => {
    if (!user) return;

    const controller = new AbortController();

    async function loadProjects() {
      try {
        const response = await fetch("/api/projects", {
          signal: controller.signal,
        });

        if (!response.ok) {
          throw new Error("Failed to load projects");
        }

        const savedProjects = await response.json();
        setProjects(savedProjects);
      } catch (error) {
        if (error.name !== "AbortError") {
          console.error(error);
        }
      }
    }

    loadProjects();

    return () => controller.abort();
  }, [user]);

  // Login
  function handleLogin(authenticatedUser) {
    setProjects([]);
    setCurrentProject(null);
    setCurrentPage("training");
    setUser(authenticatedUser);
  }

  // Logout
  async function handleLogout() {
    try {
      const response = await fetch("/api/auth/logout", {
        method: "POST",
      });

      if (!response.ok) {
        throw new Error("Failed to log out");
      }

      setUser(null);
      setProjects([]);
      setCurrentProject(null);
      setCurrentPage("training");
    } catch (error) {
      console.error(error);
      alert("Could not log out");
    }
  }

  // Create project
  async function createProject(name) {
    try {
      const response = await fetch("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name }),
      });

      if (!response.ok) {
        throw new Error("Failed to create project");
      }

      const newProject = await response.json();

      setProjects((previous) => [...previous, newProject]);
      setCurrentProject(newProject);
      setCurrentPage("training");
    } catch (error) {
      console.error(error);
      alert("Could not save project");
    }
  }

  function openProject(project) {
    setCurrentProject(project);
    setCurrentPage("training");
  }

  // Wait until session verification is complete
  if (authLoading) {
    return <p>Loading...</p>;
  }

  // Display login if no user is authenticated
  if (!user) {
    return <Login onLogin={handleLogin} />;
  }

  return (
    <>
      {currentProject === null ? (
        <ProjectOrganizer
          projects={projects}
          onCreateProject={createProject}
          onOpenProject={openProject}
          user={user}
          onLogout={handleLogout}
        />
      ) : (
        <TrainingWorkspace
          project={currentProject}
          page={currentPage}
          onBack={() => {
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
