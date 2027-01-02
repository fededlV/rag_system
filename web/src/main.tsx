import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ask, readIdentity, readReadiness } from "./api/client";
import { App } from "./app";
import { Session } from "./state/session";
import "./index.css";

const session = new Session({ readIdentity, ask });
const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App session={session} readStatus={readReadiness} />
    </StrictMode>,
  );
}
