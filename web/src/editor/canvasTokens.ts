/** Canvas cannot read CSS custom properties, so the design tokens are resolved
 * from the document once per draw. The fallbacks keep a waveform readable in a
 * headless or unstyled document, and they are the tokens' own values. */
const FALLBACK: Record<string, string> = {
  "--surface-bg": "#0F1216",
  "--surface-elevated": "#1A1F27",
  "--semantic-blue": "#4C8DFF",
  "--semantic-green": "#2EBD85",
  "--semantic-amber": "#F5A524",
  "--semantic-red": "#E5484D",
  "--text-primary": "#DDE1E6",
  "--text-muted": "#8B93A1",
};

export type CanvasPalette = Record<keyof typeof FALLBACK | string, string>;

export function paletteFor(element: Element | null | undefined): CanvasPalette {
  let style: CSSStyleDeclaration | null = null;
  const root = element?.ownerDocument?.documentElement ?? element ?? null;
  try { style = root ? globalThis.getComputedStyle?.(root) ?? null : null; } catch { style = null; }
  const resolved: CanvasPalette = {};
  for (const [name, value] of Object.entries(FALLBACK)) {
    resolved[name] = style?.getPropertyValue(name).trim() || value;
  }
  return resolved;
}

/** Token colours are opaque hex; an overlay needs the same hue at low alpha. */
export function withAlpha(color: string, alpha: number): string {
  const hex = /^#([0-9a-fA-F]{6})$/.exec(color.trim());
  if (!hex) return color;
  const value = Number.parseInt(hex[1], 16);
  return `rgba(${(value >> 16) & 255}, ${(value >> 8) & 255}, ${value & 255}, ${alpha})`;
}
