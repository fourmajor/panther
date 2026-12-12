// Style token loader: loads <session>/style.json (or ?style=<path> for styleboard),
// exposes window.STYLE, and sets CSS custom properties used by index.html / styleboard.html.

function resolveStyleUrl({ session, stylePath } = {}) {
  const qs = typeof location !== 'undefined' ? new URLSearchParams(location.search) : null;
  const override = stylePath || (qs && qs.get('style'));
  if (override) {
    if (override.startsWith('/') || override.startsWith('../') || override.startsWith('./')) {
      return override;
    }
    return `../${override}`;
  }
  if (session) return `../${session}/style.json`;
  return null;
}

export async function loadStyle({ session, stylePath, required = false } = {}) {
  const url = resolveStyleUrl({ session, stylePath });
  if (!url) {
    if (required) throw new Error('No style path or session specified');
    return null;
  }
  try {
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) {
      if (required) throw new Error(`Failed to load style tokens from ${url} (HTTP ${res.status})`);
      return null;
    }
    const tokens = await res.json();
    if (typeof window !== 'undefined') window.STYLE = tokens;
    return tokens;
  } catch (err) {
    if (required) throw err;
    return null;
  }
}

export function applyStyle(tokens, doc = document) {
  if (!tokens || !doc || !doc.documentElement) return;
  const root = doc.documentElement.style;
  const colors = tokens.colors || {};
  for (const [key, val] of Object.entries(colors)) {
    if (typeof val === 'string') root.setProperty(`--pv-color-${key}`, val);
  }
  const fonts = tokens.fonts || {};
  if (fonts.title) root.setProperty('--pv-font-title', fonts.title);
  if (fonts.caption) root.setProperty('--pv-font-caption', fonts.caption);
  if (fonts.slug) root.setProperty('--pv-font-slug', fonts.slug);

  const spacing = tokens.spacing || {};
  if (typeof spacing.margin === 'number') root.setProperty('--pv-margin', `${spacing.margin}px`);
  if (typeof spacing.captionBottom === 'number') {
    root.setProperty('--pv-caption-bottom', `${spacing.captionBottom}px`);
  }
  if (typeof spacing.titleTop === 'number') {
    root.setProperty('--pv-title-top', `${spacing.titleTop}px`);
  }
  if (typeof spacing.lineGap === 'number') {
    root.setProperty('--pv-line-gap', `${spacing.lineGap}px`);
  }
}
