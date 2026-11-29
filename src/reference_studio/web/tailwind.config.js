/** Tailwind scan for Chromatic Reference Studio. Quiet Rig tokens live in studio.src.css. */
const plugin = require("tailwindcss/plugin");

module.exports = {
  content: ["./act_depth_review.html", "./profile_coverage.html", "./depth_tagger_ui.html"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"DM Sans"', '"Segoe UI"', "system-ui", "sans-serif"],
      },
      colors: {
        app: "rgb(var(--bg-app) / <alpha-value>)",
        surface: "rgb(var(--surface) / <alpha-value>)",
        "surface-raised": "rgb(var(--surface-raised) / <alpha-value>)",
        "surface-overlay": "rgb(var(--surface-overlay) / <alpha-value>)",
        content: "rgb(var(--content) / <alpha-value>)",
        "content-muted": "rgb(var(--content-muted) / <alpha-value>)",
        "content-subtle": "rgb(var(--content-subtle) / <alpha-value>)",
        border: "rgb(var(--border) / <alpha-value>)",
        primary: "rgb(var(--accent) / <alpha-value>)",
      },
    },
  },
  plugins: [
    plugin(({ addVariant }) => {
      addVariant("on", "&.on");
      addVariant("blocked", "&.blocked");
      addVariant("folded", "[data-collapsed] &");
      addVariant("shell-folded", "#sidebar[data-collapsed] ~ &");
      addVariant("right-shut", ".right-shut &");
      addVariant("dock-shut", ".dock-shut &");
    }),
  ],
};
