/**
 * One light and one dark (crew issue #13). By default the system decides; the switch in the top
 * bar pins one. The choice lives in localStorage "dms-look" and on <html data-look>, which
 * crew-tokens.css reads. It is only the look: Ask and Operate mode stay their own setting
 * ("dms-theme", productMode.ts).
 */

export type Look = "system" | "light" | "dark";

export const LOOKS: Look[] = ["system", "light", "dark"];
const KEY = "dms-look";

export function storedLook(): Look {
  try {
    const value = window.localStorage.getItem(KEY);
    return value === "light" || value === "dark" ? value : "system";
  } catch {
    return "system";
  }
}

export function nextLook(look: Look): Look {
  return LOOKS[(LOOKS.indexOf(look) + 1) % LOOKS.length];
}

export const LOOK_LABEL: Record<Look, string> = {
  system: "Look: system",
  light: "Look: light",
  dark: "Look: dark",
};

/** The browser chrome (Safari's bar, an installed app's status area) takes the page ground. */
export function syncThemeColor(doc: Document = document): void {
  const ground = getComputedStyle(doc.documentElement).getPropertyValue("--ground").trim();
  if (ground) doc.querySelector('meta[name="theme-color"]')?.setAttribute("content", ground);
}

export function applyLook(look: Look, doc: Document = document): void {
  if (look === "system") delete doc.documentElement.dataset.look;
  else doc.documentElement.dataset.look = look;
  try {
    if (look === "system") window.localStorage.removeItem(KEY);
    else window.localStorage.setItem(KEY, look);
  } catch {
    // Private mode: the look still applies for this page.
  }
  syncThemeColor(doc);
}
