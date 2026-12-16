import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { MOCK, api } from "./api";
import "./styles.css";

// Resolve client mode explicitly before warming API lazily after initial paint.
// Embedded deployments must remain same-origin on this app-owned #root mount node.
const rootEl = document.getElementById("root");
if (!rootEl) {
  const msg = "Missing #root mount node";
  if (document.body) document.body.textContent = msg;
  throw new Error(msg);
}

createRoot(rootEl).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

queueMicrotask(() => {
  void api().catch((err) => {
    console.error(`API bootstrap failed (${MOCK ? "mock" : "http"} mode):`, err);
  });
});
