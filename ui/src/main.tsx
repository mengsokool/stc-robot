import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { FaceDemo } from "./FaceDemo";
// Fonts are bundled (not loaded from Google) because the robot may be offline.
// Only the Thai + Latin subsets and the weights the UI uses.
import "@fontsource/chakra-petch/thai-600.css";
import "@fontsource/chakra-petch/thai-700.css";
import "@fontsource/chakra-petch/latin-600.css";
import "@fontsource/chakra-petch/latin-700.css";
import "@fontsource/anuphan/thai-400.css";
import "@fontsource/anuphan/thai-500.css";
import "@fontsource/anuphan/latin-400.css";
import "@fontsource/anuphan/latin-500.css";
import "./styles.css";

// ?face opens the expression preview instead of the robot app.
const showFaceDemo = new URLSearchParams(location.search).has("face");

// Kiosk: a finger dragging a poster or a link must not start a browser drag (Chromium then
// offers to open it beside the page, in split view, and the screen is left split in two).
document.addEventListener("dragstart", (e) => e.preventDefault(), { capture: true });

createRoot(document.getElementById("root")!).render(
  <StrictMode>{showFaceDemo ? <FaceDemo /> : <App />}</StrictMode>,
);
