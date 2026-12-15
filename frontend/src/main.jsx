import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.jsx";
// Fonts are bundled with the app (no Google Fonts request), so they also work offline and when deployed.
import "@fontsource-variable/space-grotesk";
import "@fontsource-variable/source-serif-4/opsz.css";
import "@fontsource-variable/source-serif-4/opsz-italic.css";
import "@fontsource-variable/jetbrains-mono";
import "@fontsource/cmu-serif/latin-500.css";
import "@fontsource/cmu-serif/latin-700.css";
import "@fontsource/cmu-serif/latin-500-italic.css";
import "./styles.css";
import { installRipple } from "./ripple.js";

installRipple();

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
