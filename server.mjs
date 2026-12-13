import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PUBLIC_DIR = path.join(__dirname, 'public');
const DATA_PATH = path.join(__dirname, 'data', 'dashboard-data.json');
const FETCH_SCRIPT = path.join(__dirname, 'scripts', 'fetch_data.py');
const PORT = Number(process.env.PORT || 3888);

const ALLOWED_IMG_HOSTS = [
  '.28hse.com',
  '.centanet.com',
  '.midland.com.hk',
  '.ricacorp.com',
  'doc-lms.s3.ap-southeast-1.amazonaws.com',
  'rcdrive.blob.core.windows.net',
];

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
};

let refreshInFlight = null;
let lastAutoSlot = '';

function getHktClock() {
  const now = new Date();
  const fmt = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Hong_Kong',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
  const parts = Object.fromEntries(fmt.formatToParts(now).map((p) => [p.type, p.value]));
  return {
    dateStr: `${parts.year}-${parts.month}-${parts.day}`,
    hhmm: `${parts.hour}:${parts.minute}`,
    hour: Number(parts.hour),
    minute: Number(parts.minute),
  };
}

function runFetchScript() {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = new Promise((resolve, reject) => {
    const py = spawn('python', [FETCH_SCRIPT], { cwd: __dirname, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '';
    let stderr = '';
    py.stdout.on('data', (chunk) => {
      stdout += chunk.toString();
    });
    py.stderr.on('data', (chunk) => {
      stderr += chunk.toString();
    });
    py.on('close', (code) => {
      refreshInFlight = null;
      if (code === 0) {
        resolve({ ok: true, log: stdout.trim() });
      } else {
        reject(new Error(`fetch_data.py exited with ${code}: ${stderr || stdout}`));
      }
    });
    py.on('error', (err) => {
      refreshInFlight = null;
      reject(err);
    });
  });
  return refreshInFlight;
}

function isAllowedImageUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return false;
    const host = parsed.hostname.toLowerCase();
    return ALLOWED_IMG_HOSTS.some((rule) =>
      rule.startsWith('.') ? host.endsWith(rule) || host === rule.slice(1) : host === rule
    );
  } catch {
    return false;
  }
}

function sendJson(res, status, data) {
  const body = JSON.stringify(data);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
  });
  res.end(body);
}

async function handleImageProxy(reqUrl, res) {
  const target = reqUrl.searchParams.get('url');
  if (!target || !isAllowedImageUrl(target)) {
    res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('Invalid or disallowed image URL');
    return;
  }

  const parsed = new URL(target);
  let referer = 'https://www.28hse.com/';
  if (parsed.hostname.includes('centanet')) referer = 'https://hk.centanet.com/';
  else if (parsed.hostname.includes('midland') || parsed.hostname.includes('amazonaws')) {
    referer = 'https://www.midland.com.hk/';
  } else if (parsed.hostname.includes('ricacorp') || parsed.hostname.includes('rcdrive')) {
    referer = '';
  }

  try {
    const reqHeaders = {
      'User-Agent':
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
      Accept: 'image/avif,image/webp,image/apng,image/*,*/*;q=0.8',
    };
    if (referer) reqHeaders.Referer = referer;
    const upstream = await fetch(target, { headers: reqHeaders });
    if (!upstream.ok) {
      res.writeHead(upstream.status, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Upstream image error');
      return;
    }
    const contentType = upstream.headers.get('content-type') || 'image/jpeg';
    const buf = Buffer.from(await upstream.arrayBuffer());
    res.writeHead(200, {
      'Content-Type': contentType,
      'Cache-Control': 'public, max-age=3600',
    });
    res.end(buf);
  } catch (err) {
    res.writeHead(502, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end(`Proxy fetch failed: ${err.message}`);
  }
}

const server = http.createServer(async (req, res) => {
  const reqUrl = new URL(req.url || '/', `http://localhost:${PORT}`);
  const pathname = reqUrl.pathname;

  if (req.method === 'GET' && pathname === '/api/data') {
    if (!fs.existsSync(DATA_PATH)) {
      sendJson(res, 404, { error: '尚未生成樓盤數據，請先按「立即更新」。' });
      return;
    }
    try {
      const raw = fs.readFileSync(DATA_PATH, 'utf-8');
      res.writeHead(200, {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
      });
      res.end(raw);
    } catch (err) {
      sendJson(res, 500, { error: err.message });
    }
    return;
  }

  if (req.method === 'POST' && pathname === '/api/refresh') {
    try {
      const result = await runFetchScript();
      const data = JSON.parse(fs.readFileSync(DATA_PATH, 'utf-8'));
      sendJson(res, 200, { ok: true, log: result.log, data });
    } catch (err) {
      sendJson(res, 500, { ok: false, error: err.message });
    }
    return;
  }

  if (req.method === 'GET' && pathname === '/api/img') {
    await handleImageProxy(reqUrl, res);
    return;
  }

  // Static files
  let relPath = pathname === '/' ? '/index.html' : pathname;
  const safePath = path.normalize(path.join(PUBLIC_DIR, relPath));
  if (!safePath.startsWith(PUBLIC_DIR) || !fs.existsSync(safePath) || fs.statSync(safePath).isDirectory()) {
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('Not Found');
    return;
  }

  const ext = path.extname(safePath).toLowerCase();
  res.writeHead(200, { 'Content-Type': MIME_TYPES[ext] || 'application/octet-stream' });
  fs.createReadStream(safePath).pipe(res);
});

// Built-in HKT 09:00 and 18:00 auto-refresh scheduler
setInterval(() => {
  const { dateStr, hhmm } = getHktClock();
  if ((hhmm === '09:00' || hhmm === '18:00') && lastAutoSlot !== `${dateStr}_${hhmm}`) {
    lastAutoSlot = `${dateStr}_${hhmm}`;
    console.log(`[Scheduler ${dateStr} ${hhmm} HKT] 觸發定時更新...`);
    runFetchScript()
      .then((r) => console.log(`[Scheduler] 更新完成:\n${r.log}`))
      .catch((err) => console.error('[Scheduler] 更新失敗:', err.message));
  }
}, 30_000);

server.listen(PORT, '127.0.0.1', () => {
  console.log(`香港樓盤及八大指數空間已啟動：http://localhost:${PORT}`);
  console.log(`定時排程：每日香港時間 09:00 及 18:00 自動更新過去 24 小時盤源`);
});
