
import { useState } from "react";

function Login({ onLogin }) {
  // Authentication form state switches between registration and sign-in.
  const [isRegistering, setIsRegistering] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();
    setError("");

    if (!username.trim() || !password) {
      setError("Please fill in all fields.");
      return;
    }

    if (isRegistering && password !== confirmPassword) {
      setError("Passwords do not match.");
      return;
    }

    const endpoint = isRegistering
      ? "/api/auth/register"
      : "/api/auth/login";

    setLoading(true);

    try {
      const response = await fetch(endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          username: username.trim(),
          password: password,
        }),
      });

      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.error || "Authentication failed.");
      }

      onLogin(data);

    } catch (error) {
      setError(error.message);
    } finally {
      setLoading(false);
    }
  }

  function switchMode() {
    setIsRegistering(!isRegistering);
    setError("");
    setPassword("");
    setConfirmPassword("");
  }

  return (
    <div className="auth-page">
      <div className="auth-container">

        <h1>Image-based Learning Tool</h1>

        <p className="auth-subtitle">
          {isRegistering
            ? "Create your personal workspace"
            : "Sign in to your workspace"}
        </p>

        <form onSubmit={handleSubmit}>

          <label htmlFor="username">Username</label>

          <input
            id="username"
            type="text"
            placeholder="Enter username"
            value={username}
            autoComplete="username"
            onChange={event => setUsername(event.target.value)}
            required
          />

          <label htmlFor="password">Password</label>

          <input
            id="password"
            type="password"
            placeholder="Enter password"
            value={password}
            autoComplete={
              isRegistering ? "new-password" : "current-password"
            }
            onChange={event => setPassword(event.target.value)}
            required
          />

          {isRegistering && (
            <>
              <label htmlFor="confirmPassword">
                Confirm Password
              </label>

              <input
                id="confirmPassword"
                type="password"
                placeholder="Confirm password"
                value={confirmPassword}
                autoComplete="new-password"
                onChange={event =>
                  setConfirmPassword(event.target.value)
                }
                required
              />
            </>
          )}

          {error && (
            <p className="auth-error" role="alert">{error}</p>
          )}

          <button
            className="auth-submit"
            type="submit"
            disabled={loading}
          >
            {loading
              ? "Please wait..."
              : isRegistering
                ? "Create Account"
                : "Login"}
          </button>

        </form>

        <div className="auth-switch">
          <span>
            {isRegistering
              ? "Already have an account?"
              : "Don't have an account?"}
          </span>

          <button
            type="button"
            onClick={switchMode}
            disabled={loading}
          >
            {isRegistering ? "Login" : "Register"}
          </button>
        </div>

      </div>
    </div>
  );
}

export default Login;
