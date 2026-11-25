export type OrbTheme =
  | "default"
  | "emerald"
  | "cyberpunk"
  | "ocean"
  | "fire"
  | "solar"
  | "rainbow";

export interface ThemeColors {
  [key: string]: string;
  ink: string;
  paper: string;
}

/**
 * Color presets for Orb-14 in Light Mode.
 * 'default' is null so that Orb-14 utilizes its dynamic state-based colors:
 * - Idle: Pure white base + soft gray (#ffffff + #d4d4d8)
 * - Thinking: Pure white base + slate gray (#ffffff + #64748b)
 * - Speaking: Pure white base + vivid ruby red (#ffffff + #ef4444)
 */
export const THEME_COLORS: Record<OrbTheme, ThemeColors | null> = {
  default: null,
  emerald: { ink: "#ffffff", paper: "#059669" },
  cyberpunk: { ink: "#ffffff", paper: "#db2777" },
  ocean: { ink: "#ffffff", paper: "#0284c7" },
  fire: { ink: "#ffffff", paper: "#ea580c" },
  solar: { ink: "#ffffff", paper: "#ca8a04" },
  rainbow: { ink: "#ffffff", paper: "#7c3aed" }
};
