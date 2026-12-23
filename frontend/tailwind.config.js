/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      // A phone turned on its side.
      screens: { sideways: { raw: "(orientation: landscape) and (max-height: 500px)" } },
      colors: {
        ink: "#0a0e14",
      },
    },
  },
  plugins: [],
};
