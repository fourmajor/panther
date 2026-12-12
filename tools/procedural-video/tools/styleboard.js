#!/usr/bin/env node
// Renders style directions style/directions/{a,b,c}.json locally with three.js via scene/styleboard.html
// and Puppeteer, outputting <session>/out/style/direction-{a,b,c}.png and side-by-side out/style/directions.png.
// Usage: SESSION=sessions/<name> node tools/styleboard.js   (or --session <dir>)
const http = require('http'), fs = require('fs'), path = require('path'), cp = require('child_process');
const puppeteer = require('puppeteer'), { session } = require('./session');
const SES = session();
const root = path.join(__dirname, '..');
const FF = fs.existsSync('/opt/homebrew/bin/ffmpeg') ? '/opt/homebrew/bin/ffmpeg' : 'ffmpeg';
const MIME = { '.html': 'text/html', '.js': 'text/javascript', '.json': 'application/json', '.mjs': 'text/javascript' };

const server = http.createServer((req, res) => {
  const raw = decodeURIComponent(req.url.split('?')[0]);
  let base = root, rel = raw;
  if (raw.startsWith('/__session/')) { base = SES.dir; rel = raw.slice('/__session/'.length); }
  const p = path.normalize(path.join(base, rel));
  if (!p.startsWith(base) || !fs.existsSync(p) || fs.statSync(p).isDirectory()) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { 'Content-Type': MIME[path.extname(p)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  fs.createReadStream(p).pipe(res);
});

(async () => {
  const outDir = path.join(SES.dir, 'out', 'style');
  fs.mkdirSync(outDir, { recursive: true });
  const ids = ['a', 'b', 'c'];
  for (const id of ids) {
    const tf = path.join(SES.dir, 'style', 'directions', `${id}.json`);
    if (!fs.existsSync(tf)) { console.error(`Missing direction tokens: ${tf}`); process.exit(2); }
  }
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  const chromeArgs = [
    ...(process.platform === 'darwin' ? ['--use-angle=metal'] : []),
    '--enable-gpu', '--ignore-gpu-blocklist', '--enable-webgl', '--hide-scrollbars',
    '--force-device-scale-factor=1', '--window-size=1920,1080',
    '--disable-background-timer-throttling', '--force-color-profile=srgb',
  ];
  const browser = await puppeteer.launch({ headless: true, args: chromeArgs });
  const page = await browser.newPage();
  await page.setViewport({ width: 1920, height: 1080, deviceScaleFactor: 1 });
  page.on('pageerror', e => { console.error('[pageerror]', e.message); process.exit(1); });
  const cdp = await page.createCDPSession();
  const stills = [];
  for (const id of ids) {
    const url = `http://127.0.0.1:${port}/scene/styleboard.html?style=${encodeURIComponent(`/__session/style/directions/${id}.json`)}`;
    await page.goto(url, { waitUntil: 'load' });
    await page.waitForFunction('window.READY===true', { timeout: 120000 });
    const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
    const outPng = path.join(outDir, `direction-${id}.png`);
    fs.writeFileSync(outPng, Buffer.from(shot.data, 'base64'));
    stills.push(outPng);
  }
  const combined = path.join(outDir, 'directions.png');
  cp.execFileSync(FF, ['-y', '-v', 'error', ...stills.flatMap(f => ['-i', f]), '-filter_complex', `hstack=inputs=${stills.length}`, combined]);
  console.log(`styleboard [${SES.name}]: ${stills.map(f => path.relative(SES.dir, f)).join(', ')} -> ${path.relative(SES.dir, combined)}`);
  await browser.close();
  server.close();
})().catch(e => { console.error(e); process.exit(1); });
