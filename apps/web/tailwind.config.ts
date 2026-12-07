import type { Config } from "tailwindcss";
export default {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        brand: { DEFAULT: "#637545", 50: "#F6F6EC", 100: "#EBEBD8", 200: "#D5D9C0", 300: "#9BA685", 400: "#80915F", 500: "#71844F", 600: "#637545", 700: "#455230", 800: "#353F25", 900: "#262D1B" },
        sand: { DEFAULT: "#EBEBD8", 50: "#FAFAF4", 100: "#F3F3E7", 200: "#EBEBD8" },
      },
      fontFamily: { sans: ["ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "Roboto", "Inter", "sans-serif"] },
      boxShadow: { card: "0 1px 2px rgba(15,23,42,.06), 0 1px 3px rgba(15,23,42,.08)" },
    },
  },
  plugins: [],
} satisfies Config;
