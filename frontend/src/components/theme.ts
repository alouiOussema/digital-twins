import { useEffect, useState } from "react";

export interface Theme {
  dark: boolean;
  ink: string;
  muted: string;
  rule: string;
  paper: string;
}

function read(): Theme {
  const css = getComputedStyle(document.documentElement);
  const v = (name: string) => css.getPropertyValue(name).trim();
  return {
    dark: true, // the dashboard always uses its navy "mission control" theme
    ink: v("--ink"),
    muted: v("--muted"),
    rule: v("--rule"),
    paper: v("--paper"),
  };
}

/** The page colours, updated when the system switches between light and dark. */
export function useTheme(): Theme {
  const [theme, setTheme] = useState<Theme>(read);
  useEffect(() => {
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const update = () => setTheme(read());
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);
  return theme;
}
