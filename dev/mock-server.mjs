// 手元確認用の模擬サーバー。外部には一切つながない（R2とRunPodを手元の偽物で置き換える）。
//   node dev/mock-server.mjs  → http://localhost:8788 （合言葉: test）
// 画面・/api/（本物の functions/api/[[path]].js）・模擬R2（/r2/）・模擬RunPod を1つのポートで出す。
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { extname, join, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';

/** R2バインディングの最小の偽物（head/put/list/delete/get） */
export class MemBucket {
  objects = new Map();
  async head(key) { return this.objects.get(key) ?? null; }
  async get(key) { return this.objects.get(key) ?? null; }
  async put(key, body, opts = {}) {
    const bytes = body instanceof Uint8Array ? body : new TextEncoder().encode(body ?? '');
    this.objects.set(key, { key, size: bytes.length, bytes, uploaded: new Date(), customMetadata: opts.customMetadata ?? {}, type: opts.type });
  }
  async list({ prefix = '' } = {}) { return { objects: [...this.objects.values()].filter((o) => o.key.startsWith(prefix)) }; }
  async delete(keys) { for (const k of [keys].flat()) this.objects.delete(k); }
}

/** RunPodの偽物。/run を受けてから 2秒待機 → lyrics 3秒 → video 6秒 → 完了（元動画を完成品として書く）。
 *  仕上がり(mode)が速いほど video を短くする。log を渡すと受け取った設定を出す */
const VIDEO_SEC = { quality: 6, standard: 4, fast: 2 };
export function mockRunpod(bucket, realFetch = fetch, log = () => {}) {
  const jobs = new Map();
  return async (url, init = {}) => {
    const u = new URL(String(url));
    if (u.hostname !== 'api.runpod.ai') return realFetch(url, init);
    const res = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
    if (u.pathname.endsWith('/run')) {
      const id = `rp-${jobs.size + 1}`;
      const input = JSON.parse(init.body).input;
      jobs.set(id, { t0: Date.now(), input });
      log(`mock run: mode=${input.mode} keep_mic=${input.keep_mic} lyrics=${input.lyrics.length}行 background=${JSON.stringify(input.background).slice(0, 40)}`);
      return res(200, { id, status: 'IN_QUEUE' });
    }
    const id = u.pathname.split('/').pop();
    const j = jobs.get(id);
    if (!j) return res(404, { error: 'not found' });
    const s = (Date.now() - j.t0) / 1000;
    if (s < 2) return res(200, { id, status: 'IN_QUEUE' });
    if (s < 5) return res(200, { id, status: 'IN_PROGRESS', output: { stage: 'lyrics', progress: (s - 2) / 3 } });
    const v = VIDEO_SEC[j.input.mode] ?? 6;
    if (s < 5 + v) return res(200, { id, status: 'IN_PROGRESS', output: { stage: 'video', progress: (s - 5) / v } });
    const jid = j.input.job_id;
    const src = await bucket.get(`in/${jid}/video`);
    if (src) for (const n of ['tate', 'yoko']) await bucket.put(`out/${jid}/${n}.mp4`, src.bytes, { type: 'video/mp4' });
    return res(200, { id, status: 'COMPLETED', output: { ok: true, duration: 12.3, stats: { mode: j.input.mode, keep_mic: j.input.keep_mic } } });
  };
}

const PORT = Number(process.env.PORT) || 8788; // 別の模擬サーバーと重なるときは PORT で変える
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8', '.json': 'application/json' };

if (process.argv[1] && fileURLToPath(import.meta.url) === normalize(process.argv[1])) {
  const { onRequest } = await import('../functions/api/[[path]].js');
  const bucket = new MemBucket();
  globalThis.fetch = mockRunpod(bucket, fetch, console.log);
  const env = {
    PASSPHRASE: 'test', RUNPOD_API_KEY: 'x', RUNPOD_ENDPOINT_ID: 'mock', MAX_PER_DAY: '50',
    R2_ENDPOINT: `http://localhost:${PORT}/r2`, R2_BUCKET: 'zeni', R2_ACCESS_KEY_ID: 'k', R2_SECRET_ACCESS_KEY: 's', BUCKET: bucket,
  };
  http.createServer(async (req, res) => {
    const url = new URL(req.url, `http://localhost:${PORT}`);
    const body = ['GET', 'HEAD'].includes(req.method) ? null : Buffer.concat(await req.toArray());
    try {
      if (url.pathname.startsWith('/api/')) {
        const r = await onRequest({ request: new Request(url, { method: req.method, headers: req.headers, body }), env });
        res.writeHead(r.status, Object.fromEntries(r.headers)).end(Buffer.from(await r.arrayBuffer()));
      } else if (url.pathname.startsWith('/r2/zeni/')) {
        if (Date.now() > Date.parse(url.searchParams.get('X-Amz-Date').replace(/(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z/, '$1-$2-$3T$4:$5:$6Z')) + 1000 * url.searchParams.get('X-Amz-Expires')) {
          return res.writeHead(403).end('expired');
        }
        const key = decodeURIComponent(url.pathname.slice('/r2/zeni/'.length));
        if (req.method === 'PUT') { await bucket.put(key, new Uint8Array(body)); return res.writeHead(200).end(); }
        const o = await bucket.get(key);
        if (!o) return res.writeHead(404).end();
        res.writeHead(200, { 'Content-Type': o.type ?? 'application/octet-stream' }).end(Buffer.from(o.bytes));
      } else {
        const file = join(ROOT, normalize(decodeURIComponent(url.pathname)).replace(/^[/\\]+/, '') || 'index.html');
        if (!file.startsWith(ROOT)) return res.writeHead(403).end();
        const data = await readFile(file);
        res.writeHead(200, { 'Content-Type': TYPES[extname(file)] ?? 'application/octet-stream' }).end(data);
      }
    } catch (e) {
      res.writeHead(e.code === 'ENOENT' ? 404 : 500).end(String(e.message));
    }
  }).listen(PORT, () => console.log(`mock: http://localhost:${PORT}`));
}
