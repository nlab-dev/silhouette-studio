import { alignLyrics } from './align.js';
import { fillHoles } from './mask.js';

const MP = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@1.2.3';
const TF = 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.3.2/dist/transformers.min.js';
// 髪・顔・体・服を見分ける版（約16MB）。軽い通話用の版より、服や髪の縁が安定する
const SEG_MODEL = 'https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_multiclass_256x256/float32/latest/selfie_multiclass_256x256.tflite';
// shortcut: whisper-base は軽い(約80MB)が歌声の聞き取りは粗い。ずれが多ければ whisper-small（約250MB・遅い）に上げる
const ASR_MODEL = 'onnx-community/whisper-base_timestamped'; // 単語ごとの時刻が取れる版
const SEG_SIZE = 640; // 輪郭を計算する画像の長辺。大きいほど輪郭がきれいだが重い
const FONT = '"Hiragino Maru Gothic ProN", "Hiragino Sans", "Yu Gothic", sans-serif';
const OUTPUTS = [
  { label: '縦（TikTok・Instagram・YouTubeショート・X）', name: 'tate', w: 1080, h: 1920 },
  { label: '横（YouTube・X）', name: 'yoko', w: 1920, h: 1080 },
];
const MIME = ['video/mp4;codecs=avc1.640028,mp4a.40.2', 'video/mp4', 'video/webm'].find((t) => MediaRecorder.isTypeSupported(t));

const $ = (id) => document.getElementById(id);
const VERSION = '8'; // 公開するたびに上げる（画面で新旧を見分けるため）
$('ver').textContent = `版 ${VERSION}`;
const setStatus = (msg, warn = false) => { $('status').textContent = msg; $('status').className = warn ? 'warn' : ''; };
const setProgress = (v) => { $('prog').hidden = v == null; if (v != null) $('prog').value = v; };

// ---- 背景 ----
function rng(seed) { return () => (seed = (seed * 16807) % 2147483647) / 2147483647; }
function vgrad(c, w, h, stops) {
  const g = c.createLinearGradient(0, 0, 0, h);
  stops.forEach(([p, col]) => g.addColorStop(p, col));
  c.fillStyle = g; c.fillRect(0, 0, w, h);
}
const PRESETS = {
  夕焼け(c, w, h) {
    vgrad(c, w, h, [[0, '#2b1638'], [0.45, '#b8405a'], [0.75, '#f08a5d'], [1, '#ffd38a']]);
    const r = Math.min(w, h) * 0.5, x = w / 2, y = h * 0.7;
    const s = c.createRadialGradient(x, y, 0, x, y, r);
    s.addColorStop(0, '#fff6d0'); s.addColorStop(0.15, '#ffe0a0'); s.addColorStop(1, '#ffd27a00');
    c.fillStyle = s; c.fillRect(0, 0, w, h);
  },
  夜空(c, w, h) {
    vgrad(c, w, h, [[0, '#060816'], [0.7, '#1c2650'], [1, '#3b3f6e']]);
    const r = rng(7); c.fillStyle = '#fff';
    for (let i = 0; i < 250; i++) { c.globalAlpha = 0.3 + r() * 0.7; c.fillRect(r() * w, r() * h * 0.8, 1 + r() * 2.5, 1 + r() * 2.5); }
    c.globalAlpha = 1;
  },
  青空(c, w, h) { vgrad(c, w, h, [[0, '#3d8fd6'], [0.6, '#8cc8f0'], [1, '#e4f3ff']]); },
  くもり(c, w, h) { vgrad(c, w, h, [[0, '#4b5660'], [1, '#a7b1b8']]); },
  桜(c, w, h) {
    vgrad(c, w, h, [[0, '#f7c6d4'], [1, '#fff1f4']]);
    const r = rng(3);
    for (let i = 0; i < 120; i++) { c.fillStyle = `rgba(240,140,170,${0.3 + r() * 0.5})`; c.beginPath(); c.ellipse(r() * w, r() * h, 6 + r() * 10, 4 + r() * 6, r() * 3, 0, 7); c.fill(); }
  },
};
let bgPhoto = null;
function drawBg(c, w, h) {
  const choice = document.querySelector('input[name=bg]:checked').value;
  if (choice === 'photo' && bgPhoto) {
    const s = Math.max(w / bgPhoto.width, h / bgPhoto.height);
    c.drawImage(bgPhoto, (w - bgPhoto.width * s) / 2, (h - bgPhoto.height * s) / 2, bgPhoto.width * s, bgPhoto.height * s);
  } else (PRESETS[choice] ?? PRESETS.夕焼け)(c, w, h);
}
function thumb(name, draw) {
  const label = document.createElement('label');
  const input = Object.assign(document.createElement('input'), { type: 'radio', name: 'bg', value: name, checked: name === '夕焼け' });
  const cv = Object.assign(document.createElement('canvas'), { width: 90, height: 160 });
  draw?.(cv.getContext('2d'), 90, 160);
  label.append(input, cv, Object.assign(document.createElement('span'), { className: 'name', textContent: name === 'photo' ? '写真' : name }));
  $('bgs').append(label);
  return { input, cv };
}
for (const [name, fn] of Object.entries(PRESETS)) thumb(name, fn);
const photoOpt = thumb('photo', (c, w, h) => { c.fillStyle = '#3a2e31'; c.fillRect(0, 0, w, h); c.fillStyle = '#fff'; c.font = `14px ${FONT}`; c.textAlign = 'center'; c.fillText('写真を選ぶ', w / 2, h / 2); });
photoOpt.input.addEventListener('click', () => $('bgfile').click());
$('bgfile').addEventListener('change', async () => {
  const f = $('bgfile').files[0];
  if (!f) return;
  bgPhoto = await createImageBitmap(f);
  const c = photoOpt.cv.getContext('2d');
  drawBg(c, 90, 160);
});

// ---- 位置情報チェック ----
// iPhoneの動画は位置情報を「©xyz」または「...location.ISO6709」という印で持つ
const LOC_MARKS = [[0xa9, 0x78, 0x79, 0x7a], [...'ISO6709'].map((ch) => ch.charCodeAt(0))];
export async function hasLocation(blob) {
  const span = 8 << 20; // shortcut: 先頭と末尾8MBだけ見る（位置情報は動画の管理情報部分にある）。漏れが出たら全体を走査する
  for (const part of [blob.slice(0, span), blob.slice(Math.max(span, blob.size - span))]) {
    const b = new Uint8Array(await part.arrayBuffer());
    for (const mk of LOC_MARKS) {
      for (let i = b.indexOf(mk[0]); i >= 0 && i <= b.length - mk.length; i = b.indexOf(mk[0], i + 1)) {
        if (mk.every((v, k) => b[i + k] === v)) return true;
      }
    }
  }
  return false;
}

// ---- 歌詞のタイミング ----
async function timeLyrics(file, lines, duration) {
  try {
    setStatus('歌詞のタイミングを調べています（初回は約80MBの読み込みがあります）');
    const off = new OfflineAudioContext(1, 1, 16000); // 16kHzに変換して読む（音声認識の入力形式）
    const buf = await off.decodeAudioData(await file.arrayBuffer());
    const audio = new Float32Array(buf.length);
    for (let ch = 0; ch < buf.numberOfChannels; ch++) {
      const d = buf.getChannelData(ch);
      for (let i = 0; i < d.length; i++) audio[i] += d[i] / buf.numberOfChannels;
    }
    const { pipeline } = await import(TF);
    const asr = await pipeline('automatic-speech-recognition', ASR_MODEL, {
      dtype: 'q8', device: 'wasm',
      progress_callback: (p) => { if (p.status === 'progress' && p.total) setProgress(p.loaded / p.total); },
    });
    setStatus('歌詞のタイミングを調べています（歌声を聞き取り中）');
    setProgress(null);
    const out = await asr(audio, { language: 'japanese', task: 'transcribe', chunk_length_s: 30, stride_length_s: 5, return_timestamps: 'word' });
    await asr.dispose?.();
    const segs = (out.chunks ?? []).map((ch) => ({ start: ch.timestamp[0], end: ch.timestamp[1] ?? ch.timestamp[0] + 2, text: ch.text }));
    console.log('asr', segs);
    return { timed: alignLyrics(lines, segs, duration), ok: true };
  } catch (e) {
    console.error(e);
    return { timed: alignLyrics(lines, [], duration), ok: false };
  }
}

// ---- 切り抜き＋合成＋録画 ----
function drawLyric(c, text, w, h) {
  let size = Math.round(Math.min(w, h) * 0.065);
  c.font = `bold ${size}px ${FONT}`;
  const tw = c.measureText(text).width, maxW = w * 0.9;
  if (tw > maxW) { size = Math.floor((size * maxW) / tw); c.font = `bold ${size}px ${FONT}`; }
  c.textAlign = 'center';
  c.shadowColor = 'rgba(0,0,0,.85)'; c.shadowBlur = size * 0.35;
  c.fillStyle = '#fff';
  c.fillText(text, w / 2, h > w ? h * 0.74 : h * 0.9); // 縦はSNSの操作ボタンに隠れない高さ
  c.shadowBlur = 0;
}

async function render(video, actx, timed, debug) {
  setStatus('切り抜きの準備をしています');
  const { FilesetResolver, ImageSegmenter } = await import(`${MP}/vision_bundle.mjs`);
  const fileset = await FilesetResolver.forVisionTasks(`${MP}/wasm`);
  const make = (delegate) => ImageSegmenter.createFromOptions(fileset, {
    baseOptions: { modelAssetPath: SEG_MODEL, delegate },
    runningMode: 'VIDEO', outputCategoryMask: false, outputConfidenceMasks: true,
  });
  // 版7はCPUで1コマ約170ms（iPhone）＝5コマ/秒しか処理できずカクついた。GPUを使い、使えない端末だけCPUに戻す
  let delegate = 'GPU', seg;
  try { seg = await make('GPU'); } catch (e) { console.error(e); delegate = 'CPU'; seg = await make('CPU'); }
  const vw = video.videoWidth, vh = video.videoHeight, k = SEG_SIZE / Math.max(vw, vh);
  const sw = Math.round(vw * k), sh = Math.round(vh * k);
  const segCv = Object.assign(document.createElement('canvas'), { width: sw, height: sh });
  const segCtx = segCv.getContext('2d', { willReadFrequently: true });
  const maskCv = Object.assign(document.createElement('canvas'), { width: sw, height: sh });
  const maskCtx = maskCv.getContext('2d');
  const img = maskCtx.createImageData(sw, sh); // RGBは0のまま＝真っ黒。透明度だけ毎コマ書き換える

  const dest = actx.createMediaStreamDestination();
  actx.createMediaElementSource(video).connect(dest); // スピーカーには出さない（処理中は無音）
  const outs = OUTPUTS.map((o, i) => {
    const cv = i === 0 ? $('preview') : document.createElement('canvas');
    Object.assign(cv, { width: o.w, height: o.h });
    const bg = Object.assign(document.createElement('canvas'), { width: o.w, height: o.h });
    drawBg(bg.getContext('2d'), o.w, o.h);
    const stream = new MediaStream([...cv.captureStream(30).getVideoTracks(), ...dest.stream.getAudioTracks()]);
    const rec = new MediaRecorder(stream, { mimeType: MIME, videoBitsPerSecond: 8_000_000 });
    const chunks = [];
    rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    const done = new Promise((r) => (rec.onstop = () => r(new Blob(chunks, { type: rec.mimeType || MIME }))));
    return { ...o, cv, c: cv.getContext('2d'), bg, rec, done };
  });
  $('preview').hidden = false;

  let ts = 0;
  const C = 16, gw = Math.ceil(sw / C), gh = Math.ceil(sh / C); // 人物の「近く」を16px単位のマスで持つ
  const near = new Uint8Array(gw * gh), hit = new Uint8Array(gw * gh);
  const luma = new Uint8Array(sw * sh);
  const on = new Uint8Array(sw * sh), seen = new Uint8Array(sw * sh), queue = new Int32Array(sw * sh);
  const keep = new Uint8Array(sw * sh), last = new Uint8Array(sw * sh), m = new Float32Array(sw * sh);
  let emaP = -1, emaB = -1;
  const stats = { frames: 0, ms: 0, flicker: 0 }, samples = [];
  let nextSample = 0;
  const frame = (now) => {
    if (video.ended) return;
    const t0 = performance.now();
    segCtx.drawImage(video, 0, 0, sw, sh);
    const px = segCtx.getImageData(0, 0, sw, sh).data;
    const r = seg.segmentForVideo(segCv, (ts = Math.max(ts + 1, now)));
    const bgConf = r.confidenceMasks[0].getAsFloat32Array(); // 0番＝背景らしさ。人物らしさ＝1−背景
    for (let i = 0; i < m.length; i++) m[i] = 1 - bgConf[i];
    // 逆光かどうか: 人物部分と背景部分の明るさの差で判定
    let ps = 0, pn = 0, bs = 0, bn = 0;
    hit.fill(0);
    for (let i = 0; i < m.length; i++) {
      const l = (luma[i] = (px[i * 4] * 77 + px[i * 4 + 1] * 150 + px[i * 4 + 2] * 29) >> 8);
      if (m[i] > 0.7) { ps += l; pn++; } else if (m[i] < 0.2) { bs += l; bn++; }
      if (m[i] > 0.3) hit[((i / sw / C) | 0) * gw + (((i % sw) / C) | 0)] = 1;
    }
    const pAvg = ps / (pn || 1), bAvg = bs / (bn || 1);
    // 1コマごとに判定すると切り替わってチラつくので、明るさは数秒分をならしてから判定する
    if (pn) { emaP = emaP < 0 ? pAvg : emaP * 0.95 + pAvg * 0.05; emaB = emaB < 0 ? bAvg : emaB * 0.95 + bAvg * 0.05; }
    // 逆光＝人物がほぼ真っ黒。白い壁の前で人物が少し暗いだけ（照明あり）の動画は逆光扱いしない
    const backlit = emaP >= 0 && emaP < 60 && emaB - emaP > 60;
    const dark = (emaP + emaB) / 2;
    // 人物のマスを上下左右1マス広げた範囲＝「人物の近く」（離れた暗い家具や窓枠は拾わない）
    for (let y = 0; y < gh; y++) for (let x = 0; x < gw; x++) {
      let v = 0;
      for (let dy = -1; dy <= 1 && !v; dy++) for (let dx = -1; dx <= 1; dx++) {
        const yy = y + dy, xx = x + dx;
        if (yy >= 0 && yy < gh && xx >= 0 && xx < gw && hit[yy * gw + xx]) { v = 1; break; }
      }
      near[y * gw + x] = v;
    }
    // 半透明は作らない（モヤの原因）。AIが人と判断した所＋逆光なら「人物の近くの暗い画素」を黒にし、内側の穴も埋める
    // チラつき対策: 自信がはっきりしている所だけ切り替え、迷っている所(0.35〜0.65)は前のコマのままにする
    for (let i = 0; i < m.length; i++) {
      const isNear = near[((i / sw / C) | 0) * gw + (((i % sw) / C) | 0)];
      const v = m[i] > 0.65 ? 1 : m[i] < 0.35 ? 0 : keep[i];
      keep[i] = v;
      on[i] = v || (backlit && isNear && luma[i] < dark) ? 1 : 0;
    }
    r.close();
    fillHoles(on, sw, sh, seen, queue);
    const a = img.data;
    let changed = 0;
    for (let i = 0; i < on.length; i++) {
      if (on[i] !== last[i]) changed++;
      last[i] = on[i];
      a[i * 4 + 3] = on[i] * 255;
    }
    const flicker = (changed / on.length) * 100; // 前のコマから入れ替わった画素の割合(%)
    stats.flicker += flicker;
    maskCtx.putImageData(img, 0, 0);
    const t = video.currentTime;
    const line = timed.find((l) => t >= l.start && t < l.end);
    for (const o of outs) {
      const s = o.h / vh, dw = vw * s; // 人物は高さを合わせて中央に置く（背景は全面）
      o.c.drawImage(o.bg, 0, 0);
      o.c.drawImage(maskCv, (o.w - dw) / 2, 0, dw, o.h);
      if (line) drawLyric(o.c, line.text, o.w, o.h);
    }
    const ms = performance.now() - t0;
    stats.frames++; stats.ms += ms;
    if (debug && t >= nextSample && t < TL_MAX) {
      samples.push({ t, src: snap(segCv), out: snap(outs[0].cv), backlit, flicker });
      nextSample = (Math.floor(t / STEP) + 1) * STEP;
    }
    setProgress(t / video.duration);
    video.requestVideoFrameCallback(frame);
  };

  video.currentTime = 0;
  await new Promise((r) => (video.onseeked = r));
  setStatus('仕上げています（曲の長さぶん時間がかかります）');
  for (const o of outs) o.rec.start(1000);
  video.requestVideoFrameCallback(frame);
  await video.play();
  await new Promise((r) => (video.onended = r));
  for (const o of outs) o.rec.stop();
  seg.close();
  const results = await Promise.all(outs.map(async (o) => ({ ...o, blob: await o.done })));
  return { results, samples, info: { delegate, vw, vh, dur: video.duration, fps: stats.frames / video.duration, ms: stats.ms / (stats.frames || 1), flicker: stats.flicker / (stats.frames || 1) } };
}

// ---- 比較画像（不具合を伝える用）: 0.1秒ごとのコマを、時間を縦に並べたタイムライン ----
const STEP = 0.1, TL_MAX = 30; // shortcut: 先頭30秒(300コマ・3枚)まで。長い区間を見たくなったら開始位置を選べるようにする
const CW = 72, CH = 128; // 1コマの大きさ
function snap(src) {
  const cv = Object.assign(document.createElement('canvas'), { width: CW, height: CH });
  const f = Math.min(CW / src.width, CH / src.height), w = src.width * f, h = src.height * f;
  cv.getContext('2d').drawImage(src, (CW - w) / 2, (CH - h) / 2, w, h);
  return cv;
}
// 1枚=10秒。列=1秒ぶん(上から0.0→0.9秒)、列の中は「左=元・右=完成」
async function makeTimeline(frames, info) {
  const G = 4, COL = CW * 2 + G + 10, ROW = CH + 14, TOP = 54, pages = [];
  for (let p = 0; p * 100 < frames.length; p++) {
    const part = frames.slice(p * 100, p * 100 + 100);
    const cv = Object.assign(document.createElement('canvas'), { width: 10 * COL + 10, height: TOP + 10 * ROW });
    const c = cv.getContext('2d');
    c.fillStyle = '#222'; c.fillRect(0, 0, cv.width, cv.height);
    c.fillStyle = '#fff'; c.font = `15px ${FONT}`;
    c.fillText(`${p + 1}枚目 時間は各列を上→下、列は左→右(1列=1秒)  各組 左=元 右=完成  処理${info.fps.toFixed(1)}コマ/秒 平均${info.ms.toFixed(0)}ms ちらつき平均${info.flicker.toFixed(2)}% 版${VERSION}`, 10, 20);
    c.fillText(`元${info.vw}x${info.vh} ${info.dur.toFixed(1)}秒 計算:${info.delegate}  ${navigator.userAgent.slice(0, 100)}`, 10, 42);
    part.forEach((f, i) => {
      const x = 10 + Math.floor(i / 10) * COL, y = TOP + (i % 10) * ROW;
      c.drawImage(f.src, x, y); c.drawImage(f.out, x + CW + G, y);
      c.fillStyle = f.backlit ? '#ffcf6b' : '#fff'; c.font = `11px ${FONT}`; // 黄色=逆光と判定
      c.fillText(`${f.t.toFixed(1)}s ち${f.flicker.toFixed(1)}%`, x, y + CH + 11);
    });
    pages.push(await new Promise((r) => cv.toBlob(r, 'image/jpeg', 0.85)));
  }
  return pages;
}

function offer({ label, name, blob, blobs = [blob] }) {
  // 保存のたびに名前が重ならないよう、版と日時（秒まで）を入れる 例: hikaku_v8_20261130-191205_1.jpeg
  const d = new Date(), p2 = (n) => String(n).padStart(2, '0');
  const stamp = `${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}-${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}`;
  const files = blobs.map((b, i) => new File([b], `${name}_v${VERSION}_${stamp}${blobs.length > 1 ? `_${i + 1}` : ''}.${b.type.split('/')[1].split(';')[0]}`, { type: b.type }));
  const size = blobs.reduce((s, b) => s + b.size, 0);
  const btn = Object.assign(document.createElement('button'), { textContent: `${label} を保存・共有（${(size / 1e6).toFixed(1)}MB${files.length > 1 ? `・${files.length}枚` : ''}）` });
  btn.onclick = async () => {
    if (navigator.canShare?.({ files })) {
      try { await navigator.share({ files }); } catch { /* 共有画面を閉じただけ */ }
    } else {
      for (const file of files) Object.assign(document.createElement('a'), { href: URL.createObjectURL(file), download: file.name }).click();
    }
  };
  $('out').append(btn);
}

$('video').addEventListener('change', () => { $('go').disabled = !$('video').files[0]; });

$('go').addEventListener('click', async () => {
  const file = $('video').files[0];
  const lines = $('lyrics').value.split('\n').map((s) => s.trim()).filter(Boolean);
  $('go').disabled = true;
  $('out').replaceChildren();
  // iOSはタップした瞬間にしか「音付き再生」「画面消灯の防止」を許可しないので、ここで先に済ませる
  const actx = new AudioContext();
  actx.resume();
  const video = Object.assign(document.createElement('video'), { playsInline: true, src: URL.createObjectURL(file) });
  video.style.cssText = 'position:fixed;width:1px;height:1px;opacity:0;pointer-events:none';
  document.body.append(video);
  video.play().then(() => video.pause(), () => {});
  const wake = navigator.wakeLock?.request('screen').catch(() => null);

  try {
    setStatus('位置情報を確認しています');
    const hadLoc = await hasLocation(file);
    if (!video.duration) await new Promise((r, j) => { video.onloadedmetadata = r; video.onerror = () => j(new Error('この動画は読み込めませんでした')); });

    let timed = [], lyricOk = true;
    if (lines.length) ({ timed, ok: lyricOk } = await timeLyrics(file, lines, video.duration));

    const debug = $('debug').checked;
    const { results, samples, info } = await render(video, actx, timed, debug);
    for (const r of results) {
      if (await hasLocation(r.blob)) throw new Error('完成動画に位置情報が残っていたため、書き出しを取り消しました');
    }
    results.forEach(offer);
    if (debug) offer({ label: '比較画像（開発者に送る用・元の動画が写っています）', name: 'hikaku', blobs: await makeTimeline(samples, info) });
    const notes = ['できました。下のボタンから写真に保存、または各SNSに共有できます。'];
    if (hadLoc) notes.push('元の動画には位置情報が入っていましたが、完成動画には入っていません。');
    if (!lyricOk) notes.push('歌詞の自動合わせに失敗したため、歌詞は均等な間隔で表示しています。');
    if (!MIME.includes('mp4')) notes.push('この端末ではMP4で書き出せなかったため、SNSによっては投稿できない場合があります。');
    setStatus(notes.join('\n'), !lyricOk || !MIME.includes('mp4'));
  } catch (e) {
    console.error(e);
    setStatus(`止まりました: ${e.message}`, true);
  } finally {
    setProgress(null);
    $('go').disabled = false;
    video.remove();
    actx.close();
    (await wake)?.release();
  }
});
