import { useEffect, useState } from "react";

/* Every colour lives in styles.css, once for the light theme (default) and once
   for the dark one ([data-theme="dark"]). Charts can't read CSS, so they ask
   here: color("--accent") returns the value of the theme in use. */

export type Mode = "light" | "dark";
const STORAGE_KEY = "cergy-twin-theme";

export function color(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export interface Theme {
  mode: Mode;
  ink: string;
  muted: string;
  rule: string;
  paper: string;
  panel: string;
}

function read(): Theme {
  return {
    mode: (document.documentElement.dataset.theme as Mode) ?? "light",
    ink: color("--ink"),
    muted: color("--muted"),
    rule: color("--rule"),
    paper: color("--paper"),
    panel: color("--panel"),
  };
}

/** The page colours; charts redraw when the theme is switched. */
export function useTheme(): Theme {
  const [theme, setTheme] = useState<Theme>(read);
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(read()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return theme;
}

/** Light by default; the choice is remembered in this browser. */
export function useThemeMode(): [Mode, (m: Mode) => void] {
  const [mode, setMode] = useState<Mode>(() =>
    localStorage.getItem(STORAGE_KEY) === "dark" ? "dark" : "light");
  useEffect(() => {
    document.documentElement.dataset.theme = mode;
    localStorage.setItem(STORAGE_KEY, mode);
  }, [mode]);
  return [mode, setMode];
}

// a link can choose the theme (?theme=dark); the choice is then remembered
const asked = new URLSearchParams(window.location.search).get("theme");
if (asked === "dark" || asked === "light") localStorage.setItem(STORAGE_KEY, asked);

// set the theme before React draws, so the page never flashes the wrong one
document.documentElement.dataset.theme = localStorage.getItem(STORAGE_KEY) === "dark" ? "dark" : "light";
