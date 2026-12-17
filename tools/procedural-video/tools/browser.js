// Shared Puppeteer launch helper for capture.js and styleboard.js.
// Keeps Chrome sandboxed and blocks all page network requests except file:, data:, blob:,
// and explicitly registered local render server origins (http://127.0.0.1:<port> / http://localhost:<port>).

const ALLOWED_SCHEMES = new Set(['file:', 'data:', 'blob:']);
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost']);

function normalizeLocalOrigin(origin) {
  try {
    const parsed = new URL(String(origin));
    if (parsed.protocol !== 'http:') return null;
    if (!LOOPBACK_HOSTS.has(parsed.hostname)) return null;
    if (!parsed.port) return null;
    return parsed.origin;
  } catch {
    return null;
  }
}

function isAllowedRequest(url, allowedOrigins = []) {
  let parsed;
  try {
    parsed = new URL(String(url));
  } catch {
    return false;
  }
  if (ALLOWED_SCHEMES.has(parsed.protocol)) return true;
  if (parsed.protocol !== 'http:') return false;
  for (const raw of allowedOrigins || []) {
    const norm = normalizeLocalOrigin(raw);
    if (norm && parsed.origin === norm) return true;
  }
  return false;
}

function formatBlockedTarget(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl));
    return parsed.host ? `${parsed.protocol}//${parsed.host}` : parsed.protocol;
  } catch {
    return 'invalid-url';
  }
}

function defaultChromeArgs(options = {}) {
  const backend = (options.webglBackend || process.env.WEBGL_BACKEND || 'swiftshader').toLowerCase();
  const glArgs = backend === 'gpu'
    ? ['--use-gl=angle', '--enable-gpu', '--ignore-gpu-blocklist']
    : [
        // Software WebGL (ANGLE + SwiftShader): deterministic fallback for hosts without a GPU or display.
        '--use-gl=angle',
        '--use-angle=swiftshader',
        '--enable-unsafe-swiftshader',
        '--enable-gpu',
        '--ignore-gpu-blocklist',
      ];
  const vp = options.viewport || { width: 1920, height: 1080 };
  return [
    ...glArgs,
    '--enable-webgl',
    '--hide-scrollbars',
    '--force-device-scale-factor=1',
    `--window-size=${vp.width},${vp.height}`,
    '--disable-background-timer-throttling',
    '--force-color-profile=srgb',
  ];
}

async function launchPage(options = {}) {
  const puppeteer = require('puppeteer');
  const allowed = new Set();
  const allowOrigin = origin => {
    const norm = normalizeLocalOrigin(origin);
    if (!norm) throw new Error(`Refusing non-local origin: ${origin}`);
    allowed.add(norm);
    return norm;
  };
  for (const origin of options.allowedOrigins || []) allowOrigin(origin);

  const viewport = options.viewport || { width: 1920, height: 1080, deviceScaleFactor: 1 };
  const browser = await puppeteer.launch({
    headless: options.headless ?? true,
    args: defaultChromeArgs({ ...options, viewport }),
  });
  const page = await browser.newPage();
  await page.setViewport(viewport);
  await page.setRequestInterception(true);
  page.on('request', req => {
    const url = req.url();
    if (isAllowedRequest(url, allowed)) {
      req.continue().catch(() => {});
    } else {
      console.error('[blocked]', formatBlockedTarget(url));
      req.abort().catch(() => {});
    }
  });
  return { browser, page, allowOrigin, allowedOrigins: allowed };
}

module.exports = { launchPage, isAllowedRequest, formatBlockedTarget };
