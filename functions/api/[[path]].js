// クラウド処理の受け渡しAPI（Cloudflare Pages Functions）。/api/ 以下をこの1ファイルで受ける。
//
//   iPhone ─ POST /api/jobs ─────────→ ここ: 合言葉・回数を確認し、R2へ直接PUTする署名付きURLを返す
//          ─ PUT 動画 ───────────────→ R2（ここを通さない。Pagesの100MB上限に掛からない）
//          ─ POST /api/jobs/{id}/run → ここ: 設定を確かめ RunPod /run を呼ぶ（鍵はここだけが持つ）
//          ─ GET  /api/jobs/{id} ────→ ここ: RunPod /status を見て進み具合、完了なら署名付きGETを返す
//
// 身バレ対策: 動画はR2にしか置かない。バケット全体に「3日で削除」のライフサイクルを付ける前提（README）。
// 完成したら元動画はすぐ消す。ログに動画のURLや歌詞を出さない。
//
// 環境変数（Pagesの Settings → Variables。*は secret）:
//   PASSPHRASE*            合言葉（手打ちしやすさ優先で8文字・小文字と数字31種。失敗回数の制限は無い＝総当たりの柵は長さだけ。狙われたら失敗回数の制限を足す）
//   RUNPOD_API_KEY*        RUNPOD_ENDPOINT_ID
//   R2_ACCOUNT_ID          R2_BUCKET            R2_ACCESS_KEY_ID*    R2_SECRET_ACCESS_KEY*
//   R2_ENDPOINT            任意。手元の模擬R2に向けるときだけ（既定 https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com）
//   MAX_PER_DAY            任意。24時間に作れるジョブ数（既定 10）
// バインディング:
//   BUCKET                 R2バケット（R2_BUCKET と同じもの）。ジョブの控えと回数の数え上げに使う

const PRESETS = ['夕焼け', '夜空', '青空', 'くもり', '桜'];
const MODES = ['quality', 'max']; // 仕上がり: 標準／最上級（worker の pipeline.run(mode=...) と合わせる）
const OLD_MODES = ['standard', 'fast']; // 以前の「標準」「速い」。開きっぱなしの古い画面から来たら、今の標準で受ける
// worker/handler.py の上限と合わせる
const MAX_VIDEO = 2 * 1024 ** 3;
const MAX_BG = 50 * 1024 ** 2;
const MAX_LINES = 300;
const MAX_LINE_LEN = 100;
const UPLOAD_TTL = 3600; // アップロード用URLの寿命(秒)
const WORKER_TTL = 4 * 3600; // RunPodに渡すURLの寿命。下のジョブ寿命より長くする
const DOWNLOAD_TTL = 3600;
// 曲の長さ＋十数分を見込む。policyが無いと、こちらが諦めた後もジョブが走り続けて課金される
const RUNPOD_POLICY = { executionTimeout: 40 * 60 * 1000, ttl: 3 * 3600 * 1000 };
const ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

const json = (status, body, headers = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', ...headers } });

// ── R2の署名付きURL（AWS SigV4 のクエリ署名）──────────────────
const enc = (s) => encodeURIComponent(s).replace(/[!'()*]/g, (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase());
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
const utf8 = (s) => new TextEncoder().encode(s);
async function hmac(key, msg) {
  const k = await crypto.subtle.importKey('raw', typeof key === 'string' ? utf8(key) : key, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return crypto.subtle.sign('HMAC', k, utf8(msg));
}
const sha256 = async (s) => hex(await crypto.subtle.digest('SHA-256', utf8(s)));

/** origin: https://host[:port] / path: 先頭/付き・未エンコード / now: Date */
export async function presign({ method, origin, path, region, keyId, secret, expires, now = new Date() }) {
  const host = new URL(origin).host;
  const amzDate = now.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
  const day = amzDate.slice(0, 8);
  const scope = `${day}/${region}/s3/aws4_request`;
  const uri = path.split('/').map(enc).join('/');
  const q = {
    'X-Amz-Algorithm': 'AWS4-HMAC-SHA256',
    'X-Amz-Credential': `${keyId}/${scope}`,
    'X-Amz-Date': amzDate,
    'X-Amz-Expires': String(expires),
    'X-Amz-SignedHeaders': 'host',
  };
  const qs = Object.keys(q).sort().map((k) => `${enc(k)}=${enc(q[k])}`).join('&');
  const canonical = [method, uri, qs, `host:${host}\n`, 'host', 'UNSIGNED-PAYLOAD'].join('\n');
  const toSign = ['AWS4-HMAC-SHA256', amzDate, scope, await sha256(canonical)].join('\n');
  let k = await hmac('AWS4' + secret, day);
  for (const part of [region, 's3', 'aws4_request']) k = await hmac(k, part);
  return `${origin}${uri}?${qs}&X-Amz-Signature=${hex(await hmac(k, toSign))}`;
}
const r2url = (env, method, key, expires) => presign({
  method, expires, region: 'auto',
  origin: env.R2_ENDPOINT || `https://${env.R2_ACCOUNT_ID}.r2.cloudflarestorage.com`,
  path: `/${env.R2_BUCKET}/${key}`,
  keyId: env.R2_ACCESS_KEY_ID, secret: env.R2_SECRET_ACCESS_KEY,
});

// ── 入口 ───────────────────────────────────────────────
const keys = (id) => ({ job: `jobs/${id}`, video: `in/${id}/video`, bg: `in/${id}/bg`, tate: `out/${id}/tate.mp4`, yoko: `out/${id}/yoko.mp4` });

export async function onRequest({ request, env }) {
  const need = ['PASSPHRASE', 'RUNPOD_API_KEY', 'RUNPOD_ENDPOINT_ID', 'R2_BUCKET', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'BUCKET'];
  if (need.some((k) => !env[k]) || !(env.R2_ACCOUNT_ID || env.R2_ENDPOINT)) return json(503, { error: 'サーバーの設定が済んでいません' });

  // 合言葉。ハッシュ同士を比べて、長さや一致位置で時間が変わらないようにする
  const given = (request.headers.get('authorization') ?? '').replace(/^Bearer\s+/i, '');
  if (!given || (await sha256(given)) !== (await sha256(env.PASSPHRASE))) return json(401, { error: '合言葉が違います' });

  const parts = new URL(request.url).pathname.split('/').filter(Boolean); // ['api','jobs',id?,'run'?]
  if (parts[1] !== 'jobs' || parts.length > 4) return json(404, { error: 'not found' });
  const id = parts[2];
  if (id !== undefined && !ID_RE.test(id)) return json(404, { error: 'ジョブが見つかりません' });
  const m = request.method;
  if (parts.length === 2 && m === 'POST') return create(env);
  if (parts.length === 3 && m === 'GET') return status(env, id);
  if (parts.length === 4 && parts[3] === 'run' && m === 'POST') return run(env, id, request);
  return json(405, { error: 'method not allowed' });
}

// POST /api/jobs → { job_id, upload: { video, bg } }
async function create(env) {
  // 回数制限: 直近24時間に作ったジョブの控えを数える（R2は書いた直後から一覧に出る）。
  // shortcut: 一覧は1000件まで見る。利用者1人・日次上限10の前提。人が増えたら Durable Objects に移す
  const limit = Number(env.MAX_PER_DAY) || 10;
  const since = Date.now() - 86400_000;
  const listed = await env.BUCKET.list({ prefix: 'jobs/', limit: 1000 });
  const recent = listed.objects.filter((o) => new Date(o.uploaded).getTime() > since).length;
  if (recent >= limit) return json(429, { error: `24時間に${limit}回までです。時間をおいてお試しください` }, { 'Retry-After': '3600' });

  const id = crypto.randomUUID();
  const k = keys(id);
  await env.BUCKET.put(k.job, '', { customMetadata: { created: String(Date.now()) } });
  const [video, bg] = await Promise.all([r2url(env, 'PUT', k.video, UPLOAD_TTL), r2url(env, 'PUT', k.bg, UPLOAD_TTL)]);
  return json(200, { job_id: id, upload: { video, bg } });
}

// POST /api/jobs/{id}/run  body: { background: { preset } | { image: true }, lyrics: [..], keep_mic?: bool, mode?: 'quality'|'max' }
async function run(env, id, request) {
  const k = keys(id);
  const job = await env.BUCKET.head(k.job);
  if (!job) return json(404, { error: 'ジョブが見つかりません（3日たつと消えます）' });
  if (job.customMetadata?.rp) return json(409, { error: 'このジョブはもう処理を始めています' });

  if (Number(request.headers.get('content-length') ?? 0) > 64 * 1024) return json(413, { error: '設定が大きすぎます' });
  let body;
  try { body = await request.json(); } catch { return json(400, { error: '設定を読めませんでした' }); }
  const bgIn = body?.background ?? {};
  const lyrics = Array.isArray(body?.lyrics) ? body.lyrics : [];
  if (lyrics.length > MAX_LINES || lyrics.some((l) => typeof l !== 'string' || l.length > MAX_LINE_LEN)) {
    return json(400, { error: `歌詞は${MAX_LINES}行・1行${MAX_LINE_LEN}文字までです` });
  }
  // 既定値は「項目が無い」ときだけ。null などは知らない値として断る
  const keepMic = body?.keep_mic === undefined ? false : body.keep_mic;
  const mode = body?.mode === undefined || OLD_MODES.includes(body.mode) ? 'quality' : body.mode;
  if (typeof keepMic !== 'boolean') return json(400, { error: '「マイクを残す」の指定が違います' });
  if (!MODES.includes(mode)) return json(400, { error: '「仕上がり」の指定が違います' });

  const video = await env.BUCKET.head(k.video);
  if (!video || video.size === 0) return json(400, { error: '動画が届いていません。もう一度お試しください' });
  if (video.size > MAX_VIDEO) return json(413, { error: '動画が大きすぎます（2GBまで）' });

  let background;
  if (bgIn.image === true) {
    const bg = await env.BUCKET.head(k.bg);
    if (!bg || bg.size === 0) return json(400, { error: '背景の写真が届いていません' });
    if (bg.size > MAX_BG) return json(413, { error: '背景の写真が大きすぎます（50MBまで）' });
    background = { image_url: await r2url(env, 'GET', k.bg, WORKER_TTL) };
  } else if (PRESETS.includes(bgIn.preset)) {
    background = { preset: bgIn.preset };
  } else return json(400, { error: '背景の指定が違います' });

  const input = {
    job_id: id,
    video_url: await r2url(env, 'GET', k.video, WORKER_TTL),
    outputs: { tate: await r2url(env, 'PUT', k.tate, WORKER_TTL), yoko: await r2url(env, 'PUT', k.yoko, WORKER_TTL) },
    background,
    lyrics,
    keep_mic: keepMic,
    mode,
  };
  let res;
  try {
    res = await fetch(`https://api.runpod.ai/v2/${env.RUNPOD_ENDPOINT_ID}/run`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${env.RUNPOD_API_KEY}` },
      body: JSON.stringify({ input, policy: RUNPOD_POLICY }),
    });
  } catch { return json(502, { error: '処理サーバーへ届きませんでした' }); }
  const out = await res.json().catch(() => null);
  if (!res.ok || !out?.id) return json(502, { error: `処理サーバーが受け付けませんでした（${res.status}）` });
  await env.BUCKET.put(k.job, '', { customMetadata: { ...job.customMetadata, rp: String(out.id) } });
  return json(202, { state: 'queued' });
}

// GET /api/jobs/{id} → { state: waiting_upload|queued|running|done|error, stage?, progress?, outputs?, duration?, error? }
async function status(env, id) {
  const k = keys(id);
  const job = await env.BUCKET.head(k.job);
  if (!job) return json(404, { error: 'ジョブが見つかりません（3日たつと消えます）' });
  const meta = job.customMetadata ?? {};
  const done = async (duration) => json(200, {
    state: 'done', duration: Number(duration) || null,
    outputs: { tate: await r2url(env, 'GET', k.tate, DOWNLOAD_TTL), yoko: await r2url(env, 'GET', k.yoko, DOWNLOAD_TTL) },
  });
  // RunPod は完了後30分で結果を消すので、完了は控えに書いておき、以後はそれを見る
  if (meta.done) return done(meta.duration);
  if (!meta.rp) return json(200, { state: 'waiting_upload' });

  let res;
  try {
    res = await fetch(`https://api.runpod.ai/v2/${env.RUNPOD_ENDPOINT_ID}/status/${encodeURIComponent(meta.rp)}`, {
      headers: { Authorization: `Bearer ${env.RUNPOD_API_KEY}` },
    });
  } catch { return json(502, { error: '処理サーバーへ届きませんでした' }); }
  if (res.status === 404) {
    // 完了後30分の間に一度も見に来なかったときは、完成品がR2に揃っているかで判断する
    const [t, y] = await Promise.all([env.BUCKET.head(k.tate), env.BUCKET.head(k.yoko)]);
    return t && y ? done(null) : json(200, { state: 'error', error: '処理の記録が見つかりません。もう一度やり直してください' });
  }
  if (!res.ok) return json(502, { error: `処理サーバーが ${res.status} を返しました` });
  const s = await res.json().catch(() => ({}));
  let out = s.output;
  if (typeof out === 'string') { try { out = JSON.parse(out); } catch { /* 文字列の進捗はそのまま */ } }

  switch (s.status) {
    case 'IN_QUEUE': return json(200, { state: 'queued' });
    case 'IN_PROGRESS': return json(200, { state: 'running', stage: out?.stage ?? null, progress: Number.isFinite(out?.progress) ? out.progress : null });
    case 'COMPLETED': {
      if (!out?.ok) return json(200, { state: 'error', error: String(out?.error ?? '処理に失敗しました') });
      await env.BUCKET.put(k.job, '', { customMetadata: { ...meta, done: '1', duration: String(out.duration ?? '') } });
      await env.BUCKET.delete([k.video, k.bg]); // 元動画はもう要らない。3日を待たずに消す
      return done(out.duration);
    }
    case 'FAILED': case 'CANCELLED': case 'TIMED_OUT':
      return json(200, { state: 'error', error: `処理が止まりました（${s.status}）${s.error ? ': ' + String(s.error).slice(0, 200) : ''}` });
    default: return json(502, { error: '処理サーバーの返事を読めませんでした' });
  }
}
