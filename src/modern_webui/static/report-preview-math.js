"use strict";

if (typeof window.renderMathInElement === "function" && document.body) {
  window.renderMathInElement(document.body, {
    delimiters: [
      { left: "$$", right: "$$", display: true },
      { left: "\\\\[", right: "\\\\]", display: true },
      { left: "\\\\(", right: "\\\\)", display: false },
      { left: "\\[", right: "\\]", display: true },
      { left: "\\(", right: "\\)", display: false },
      { left: "$", right: "$", display: false },
    ],
    ignoredClasses: ["katex", "katex-display", "MathJax", "MathJax_Display"],
    trust: false,
    throwOnError: false,
  });
}
