import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { FaceDemo } from "./FaceDemo";
import "./styles.css";

// ?face opens the expression preview instead of the robot app.
const showFaceDemo = new URLSearchParams(location.search).has("face");

createRoot(document.getElementById("root")!).render(
  <StrictMode>{showFaceDemo ? <FaceDemo /> : <App />}</StrictMode>,
);
