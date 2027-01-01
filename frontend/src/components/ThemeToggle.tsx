import { useLayoutEffect, useState } from "react";
import { Moon, Sun } from "lucide-react";

const storageKey = "muxceus.theme";

export function useThemeToggle() {
  const [light, setLight] = useState(() => {
    try { return localStorage.getItem(storageKey) === "light"; }
    catch { return false; }
  });

  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = light ? "light" : "dark";
    const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
    if (meta) meta.content = getComputedStyle(root).getPropertyValue("--bg").trim();
  }, [light]);

  function toggle() {
    setLight(!light);
    try { localStorage.setItem(storageKey, light ? "dark" : "light"); }
    catch { /* Still switch for this session if storage is blocked. */ }
  }

  const label = light ? "Switch to dark mode" : "Switch to light mode";
  return (
    <button className="icon-btn theme-toggle" type="button" title={label} aria-label={label} onClick={toggle}>
      {light ? <Moon size={18} aria-hidden="true" /> : <Sun size={18} aria-hidden="true" />}
    </button>
  );
}
