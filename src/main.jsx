import React from "react";
import { createRoot } from "react-dom/client";
import SequenceTerminal from "./SequenceTerminal.jsx";
import "./styles.css";

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <SequenceTerminal />
  </React.StrictMode>
);
