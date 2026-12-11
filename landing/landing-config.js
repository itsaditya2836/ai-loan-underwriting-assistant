// Default settings for the landing page when it is opened as plain static files.
// When FastAPI serves the page (http://<api-host>/landing/), the API answers this
// same path from WORKBENCH_URL in .env, so the Launch button opens the right port.
window.LANDING_CONFIG = {
  workbenchUrl: "http://localhost:8501",
};
