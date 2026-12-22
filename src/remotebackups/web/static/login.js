"use strict";

// The page asks for WEB_TOKEN once; the answer is a session cookie the browser sends from then on
// With only a sign-in provider set there is no token form on the page
document.getElementById("login")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = document.getElementById("login-error");
  error.hidden = true;
  const response = await fetch("/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token: document.getElementById("token").value }),
  });
  if (response.ok) {
    location.href = "/";
    return;
  }
  const body = await response.json().catch(() => ({}));
  error.textContent = body.detail || `${response.status} ${response.statusText}`;
  error.hidden = false;
});
