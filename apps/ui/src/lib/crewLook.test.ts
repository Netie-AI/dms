import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/**
 * The one Netie look (crew issue #13). Reads every stylesheet and every class string in the UI
 * and fails on a colour, a text size, a font or a weight that is not in the Crew list.
 *
 * The list is src/crew-tokens.css: its colour literals are the only colours, and the sizes are
 * 12 small, 13 table, 14 body and section, 15 talk, 20 page, 28 one figure; 16 only in a field
 * on a phone, 11 only for a phone tab label. Weights 400, 500, 600. One family (var(--sans)),
 * and the monospace face for SQL. No gradient, no glow, and a shadow only from a --shade token.
 */

const ui = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const src = join(ui, "src");
const TOKENS_FILE = join(src, "crew-tokens.css");

function walk(dir: string, keep: (p: string) => boolean, out: string[] = []): string[] {
  for (const f of readdirSync(dir)) {
    const p = join(dir, f);
    if (statSync(p).isDirectory()) walk(p, keep, out);
    else if (keep(p)) out.push(p);
  }
  return out;
}

const isTest = (p: string) => /\.test\.tsx?$/.test(p) || p.includes("__fixtures__") || p.includes("__snapshots__");
const cssFiles = () => walk(src, (p) => p.endsWith(".css"));
const codeFiles = () => walk(src, (p) => /\.tsx?$/.test(p) && !isTest(p));
const rel = (p: string) => relative(ui, p);

const HEX = /#[0-9a-fA-F]{3,8}\b/g;
const RGB = /\b(?:rgba?|hsla?)\([^)]*\)/g;
const NAMED = /:\s*[^;{}]*(?<![\w-])(white|black|red|green|blue|gray|grey|silver|navy|teal|orange|yellow|purple|pink)\b/g;

/** Colours that are not the app's own: what is beside a deck that fills the screen, and the swatch of each look a deck can have. */
const OF_A_DECK: Record<string, Set<string>> = {
  "src/components/slides/slides.css": new Set(["#000"]),
  "src/components/slides/SlidesStudio.tsx": new Set([
    "#ffffff", "#12a184", "#f4f6f8", "#123a63", "#f7f2ea", "#b4472e", "#e1251b", "#101614", "#35d0a5",
  ]),
};

function norm(colour: string): string {
  return colour.toLowerCase().replace(/\s+/g, " ").replace(/\(\s+/g, "(").replace(/\s+\)/g, ")");
}

function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

/** The colours Crew uses: every literal in the token file. */
function allowedColours(): Set<string> {
  const css = stripComments(readFileSync(TOKENS_FILE, "utf8"));
  return new Set([...(css.match(HEX) ?? []), ...(css.match(RGB) ?? [])].map(norm));
}

/** Innermost rule blocks as [selector, body]. Nested @media blocks come out as their inner rules. */
function rules(css: string): Array<[string, string]> {
  const out: Array<[string, string]> = [];
  for (const m of stripComments(css).matchAll(/([^{}]+)\{([^{}]*)\}/g)) out.push([m[1].trim(), m[2]]);
  return out;
}

function decls(body: string): Array<[string, string]> {
  return body
    .split(";")
    .map((d) => d.trim())
    .filter((d) => d.includes(":"))
    .map((d) => [d.slice(0, d.indexOf(":")).trim().toLowerCase(), d.slice(d.indexOf(":") + 1).trim()]);
}

/** A length as whole px, or null when it is not a plain length. */
function px(value: string): number | null {
  const m = /^(\d*\.?\d+)(px|rem)$/.exec(value.trim());
  if (!m) return null;
  return m[2] === "rem" ? Number(m[1]) * 16 : Number(m[1]);
}

const SIZES = new Set([12, 13, 14, 15, 20, 28]);
const FIELD_ON_PHONE = 16;
const TAB_LABEL = 11;
const WEIGHTS = new Set(["400", "500", "600", "normal", "inherit"]);

function sizeOk(value: string, selector: string): boolean {
  if (/^var\(--(s-[a-z]+|text-[a-z]+)\)$/.test(value) || value === "inherit" || value === "1em") return true;
  const n = px(value);
  if (n == null) return false;
  if (SIZES.has(n)) return true;
  if (n === FIELD_ON_PHONE && /\b(input|textarea|select)\b/.test(selector)) return true;
  if (n === TAB_LABEL && selector.includes("tab-bar")) return true;
  return false;
}

/** Every problem in one stylesheet. */
export function cssProblems(file: string, css: string): string[] {
  const bad: string[] = [];
  const where = rel(file);
  const tokens = file === TOKENS_FILE;
  const colours = allowedColours();
  const plain = stripComments(css);
  if (!tokens) {
    for (const c of [...(plain.match(HEX) ?? []), ...(plain.match(RGB) ?? [])]) {
      if (!colours.has(norm(c)) && !OF_A_DECK[where]?.has(norm(c))) bad.push(`${where}: colour ${c} is not a Crew token`);
    }
    for (const m of plain.matchAll(NAMED)) bad.push(`${where}: named colour ${m[1]}`);
  }
  if (/gradient\(/.test(plain)) bad.push(`${where}: gradient`);
  if (/text-shadow|drop-shadow/.test(plain)) bad.push(`${where}: glow`);
  for (const [selector, body] of rules(css)) {
    const fontFace = selector.startsWith("@font-face");
    for (const [prop, value] of decls(body)) {
      if (prop === "font-size" && !sizeOk(value, selector)) bad.push(`${where}: ${selector} font-size ${value}`);
      if (/^--text-[a-z0-9]+$/.test(prop) && !sizeOk(value, selector)) bad.push(`${where}: ${prop} ${value}`);
      if (prop === "font-weight" && !fontFace && !WEIGHTS.has(value)) bad.push(`${where}: ${selector} font-weight ${value}`);
      if (/^--font-weight-/.test(prop) && !WEIGHTS.has(value) && value !== "initial")bad.push(`${where}: ${prop} ${value}`);
      if (prop === "font-family" && fontFace && value !== '"Inter Crew"') bad.push(`${where}: @font-face ${value}`);
      if (prop === "font-family" && !fontFace && !/^(var\(--(sans|show|font-sans|font-mono)\)|inherit)$/.test(value)) {
        bad.push(`${where}: ${selector} font-family ${value}`);
      }
      if (/^--font-(?!weight)[a-z-]+$/.test(prop) && !/^var\(--(sans|show)\)$/.test(value)) bad.push(`${where}: ${prop} ${value}`);
      if (prop === "font" || prop === "font-style" && value === "italic" && !fontFace) bad.push(`${where}: ${selector} ${prop} ${value}`);
      if (prop === "box-shadow" && !/^(none|var\(--(shade-[123]|edge|well)\)(\s*,\s*var\(--(shade-[123]|edge|well)\))*)$/.test(value)) {
        bad.push(`${where}: ${selector} box-shadow ${value}`);
      }
    }
  }
  for (const [selector, body] of rules(css)) {
    if (/(^|[;\s])color:\s*var\(--color-on-accent\)/.test(body) && !/background(-color)?:\s*var\(--color-fill(-2)?\)/.test(body)) {
      bad.push(`${where}: ${selector} has white words, so its ground is --color-fill (the accent is light in the dark look)`);
    }
  }
  if (tokens) {
    const body = stripComments(css);
    if (!/--sans:\s*"Inter Crew"/.test(body)) bad.push(`${where}: --sans is not Inter Crew`);
  }
  return bad;
}

/** Class strings and inline styles in one source file. */
export function codeProblems(file: string, code: string): string[] {
  const bad: string[] = [];
  const where = rel(file);
  const tabBar = file.endsWith("TabBar.tsx");
  for (const m of code.matchAll(/\btext-\[(\d*\.?\d+(?:px|rem))\]/g)) {
    const n = px(m[1])!;
    const ok = SIZES.has(n) || (n === TAB_LABEL && tabBar);
    if (!ok) bad.push(`${where}: text-[${m[1]}]`);
  }
  for (const m of code.matchAll(/(?<![\w-])(?:[a-z0-9]+:)*text-(lg|xl|[2-9]xl)(?![\w-])/g)) bad.push(`${where}: text-${m[1]}`);
  for (const m of code.matchAll(/(?<![\w-])(?:[a-z0-9]+:)*font-(bold|extrabold|black|light|extralight|thin|serif)(?![\w-])/g)) {
    bad.push(`${where}: font-${m[1]}`);
  }
  for (const m of code.matchAll(/font-\[family-name:([^\]]+)\]/g)) {
    if (!/^var\(--(sans|show)\)$/.test(m[1])) bad.push(`${where}: font family ${m[1]}`);
  }
  if (/(?<![\w-])italic(?![\w-])/.test(code.replace(/\/\/.*|\/\*[\s\S]*?\*\//g, ""))) bad.push(`${where}: italic`);
  const colours = allowedColours();
  for (const m of code.matchAll(/\[(#[0-9a-fA-F]{3,8})\]|["'`](#[0-9a-fA-F]{3,8})["'`]/g)) {
    if (!colours.has(norm(m[1] ?? m[2])) && !OF_A_DECK[where]?.has(norm(m[1] ?? m[2]))) bad.push(`${where}: colour ${m[0]}`);
  }
  for (const m of code.matchAll(/(?<![\w-])(?:[a-z0-9]+:)*(bg-gradient-[a-z-]+|gradient\()/g)) bad.push(`${where}: ${m[1]}`);
  for (const m of code.matchAll(/(?<=["'`\s])(?:[a-z0-9]+:)*shadow(-(?:sm|md|lg|xl|2xl|inner))?(?=["'`\s])/g)) {
    bad.push(`${where}: shadow${m[1] ?? ""} (use shadow-[var(--shade-3)] on what floats)`);
  }
  for (const m of code.matchAll(/(?<![\w-])(?:[a-z0-9]+:)*(?:text|bg|border|ring|outline|fill|stroke|from|to|via|decoration|divide|caret|accent)-(?:white|black|(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3})(?![\w-])/g)) {
    bad.push(`${where}: palette colour ${m[0]}`);
  }
  return bad;
}

describe("the one Netie look", () => {
  it("has the Crew token file", () => {
    expect(existsSync(TOKENS_FILE)).toBe(true);
  });

  it("every stylesheet uses only Crew colours, sizes, weights, the one family and token shadows", () => {
    const bad = cssFiles().flatMap((f) => cssProblems(f, readFileSync(f, "utf8")));
    expect(bad).toEqual([]);
  });

  it("every class string uses only the Crew sizes and weights, no serif, gradient, raw colour or ad hoc shadow", () => {
    const bad = codeFiles().flatMap((f) => codeProblems(f, readFileSync(f, "utf8")));
    expect(bad).toEqual([]);
  });

  it("loads no font from a CDN and the page chrome colour is a Crew ground", () => {
    const html = readFileSync(join(ui, "index.html"), "utf8");
    expect(html).not.toMatch(/fonts\.googleapis|fonts\.gstatic|cdn\.|unpkg|jsdelivr/);
    const colours = allowedColours();
    for (const c of html.match(HEX) ?? []) expect(colours.has(norm(c)), `index.html ${c}`).toBe(true);
    const manifest = readFileSync(join(ui, "public", "manifest.json"), "utf8");
    for (const c of manifest.match(HEX) ?? []) expect(colours.has(norm(c)), `manifest.json ${c}`).toBe(true);
  });

  it("the checker itself catches what it is for", () => {
    const f = join(src, "probe.css");
    expect(cssProblems(f, ".a { color: #00ff87; }")).toHaveLength(1);
    expect(cssProblems(f, ".a { color: #0d6b5c; }")).toEqual([]);
    expect(cssProblems(f, ".a { font-size: 17px; }")).toHaveLength(1);
    expect(cssProblems(f, ".a { font-size: 0.875rem; }")).toEqual([]);
    expect(cssProblems(f, "@media (max-width: 1px) { input { font-size: 16px; } }")).toEqual([]);
    expect(cssProblems(f, ".a { font-size: 16px; }")).toHaveLength(1);
    expect(cssProblems(f, '.a { font-family: "Fraunces", serif; }')).toHaveLength(1);
    expect(cssProblems(f, ".a { font-weight: 700; }")).toHaveLength(1);
    expect(cssProblems(f, ".a { background: linear-gradient(red, blue); }").length).toBeGreaterThan(0);
    expect(cssProblems(f, ".a { box-shadow: 0 0 16px 1px var(--main); }")).toHaveLength(1);
    expect(cssProblems(f, ".a { box-shadow: var(--shade-3); }")).toEqual([]);
    expect(cssProblems(f, ".a { background: var(--color-accent); color: var(--color-on-accent); }")).toHaveLength(1);
    expect(cssProblems(f, ".a { background: var(--color-fill); color: var(--color-on-accent); }")).toEqual([]);
    const t = join(src, "Probe.tsx");
    expect(codeProblems(t, '<p className="text-[17px] font-bold" />')).toHaveLength(2);
    expect(codeProblems(t, '<p className="text-3xl" />')).toHaveLength(1);
    expect(codeProblems(t, '<p className="text-[13px] font-semibold text-sm" />')).toEqual([]);
    expect(codeProblems(t, '<p className="bg-[#050505] shadow-sm" />')).toHaveLength(2);
    expect(codeProblems(t, '<p className="bg-[#fff]" />')).toEqual([]);
    expect(codeProblems(t, '<p className="shadow-[var(--shade-3)]" />')).toEqual([]);
    expect(codeProblems(t, '<p className="font-[family-name:var(--font-display)]" />')).toHaveLength(1);
    expect(codeProblems(t, '<p className="text-white" />')).toHaveLength(1);
  });
});
