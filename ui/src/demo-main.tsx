import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource/chakra-petch/thai-600.css";
import "@fontsource/chakra-petch/thai-700.css";
import "@fontsource/chakra-petch/latin-600.css";
import "@fontsource/chakra-petch/latin-700.css";
import "@fontsource/anuphan/thai-400.css";
import "@fontsource/anuphan/thai-500.css";
import "@fontsource/anuphan/latin-400.css";
import "@fontsource/anuphan/latin-500.css";
import { FaceDemo } from "./FaceDemo";
import "./styles.css";

// Hosted preview of the robot's face and status capsule (see vite.demo.config.ts).
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <FaceDemo />
  </StrictMode>,
);
