// 処理はクラウドGPU（functions/api/ 経由で RunPod）。この画面は送る・待つ・受け取るだけ
const FONT = '"Hiragino Maru Gothic ProN", "Hiragino Sans", "Yu Gothic", sans-serif';
const OUTPUTS = [
  { label: '縦（TikTok・Instagram・YouTubeショート・X）', name: 'tate' },
  { label: '横（YouTube・X）', name: 'yoko' },
];

const $ = (id) => document.getElementById(id);
const VERSION = '10'; // 公開するたびに上げる（画面で新旧を見分けるため）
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

// ---- 受け取った完成動画を保存・共有 ----
function offer({ label, name, blob }) {
  // 保存のたびに名前が重ならないよう、版と日時（秒まで）を入れる 例: tate_v9_20261130-191205.mp4
  const d = new Date(), p2 = (n) => String(n).padStart(2, '0');
  const stamp = `${d.getFullYear()}${p2(d.getMonth() + 1)}${p2(d.getDate())}-${p2(d.getHours())}${p2(d.getMinutes())}${p2(d.getSeconds())}`;
  const files = [new File([blob], `${name}_v${VERSION}_${stamp}.mp4`, { type: 'video/mp4' })];
  const btn = Object.assign(document.createElement('button'), { textContent: `${label} を保存・共有（${(blob.size / 1e6).toFixed(1)}MB）` });
  btn.onclick = async () => {
    if (navigator.canShare?.({ files })) {
      try { await navigator.share({ files }); } catch { /* 共有画面を閉じただけ */ }
    } else {
      for (const file of files) Object.assign(document.createElement('a'), { href: URL.createObjectURL(file), download: file.name }).click();
    }
  };
  $('out').append(btn);
}

// ---- クラウドとのやりとり（functions/api/[[path]].js）----
const PASS_KEY = 'zeni.pass', JOB_KEY = 'zeni.job';
$('pass').value = localStorage.getItem(PASS_KEY) ?? '';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(path, body) {
  const r = await fetch(`/api/jobs${path}`, {
    method: body === undefined ? 'GET' : 'POST', cache: 'no-store',
    headers: { Authorization: `Bearer ${$('pass').value.trim()}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(res.error ?? `サーバーが ${r.status} を返しました`), { status: r.status });
  return res;
}

// shortcut: 1回のPUTで送る（途中で切れたら最初から）。電波の悪い所で失敗が続くなら R2 のマルチパートで続きから送る
function upload(url, blob, label) {
  return new Promise((ok, ng) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url);
    xhr.upload.onprogress = (e) => {
      setStatus(`${label}を送っています ${Math.round((e.loaded / blob.size) * 100)}%（送り終わるまで画面を開いたままにしてください）`);
      setProgress(e.loaded / blob.size);
    };
    xhr.onload = () => (xhr.status < 300 ? ok() : ng(new Error(`${label}を送れませんでした（${xhr.status}）`)));
    xhr.onerror = xhr.ontimeout = () => ng(new Error(`通信が切れて${label}を送れませんでした。電波の良い所でもう一度お試しください`));
    xhr.send(blob);
  });
}

const STAGES = { lyrics: '歌詞のタイミングを合わせています', video: 'シルエットに仕上げています', done: '仕上げの確認をしています' };
async function watch(id) {
  for (;;) {
    let s;
    try { s = await api(`/${id}`); } catch (e) {
      if (e.status) throw e;
      setStatus('通信を待っています（電波が戻れば続きを確認します）'); // 画面を消した間などに届かなかっただけ
      await sleep(5000);
      continue;
    }
    if (s.state === 'done') return s;
    if (s.state === 'error') throw new Error(s.error);
    if (s.state === 'waiting_upload') throw new Error('動画が届いていませんでした。もう一度「仕上げる」を押してください');
    const stage = s.state === 'queued' ? '順番待ちです（久しぶりのときは準備に数分かかります）' : STAGES[s.stage] ?? '処理しています';
    setStatus(`${stage}${s.progress != null ? ` ${Math.round(s.progress * 100)}%` : ''}\n数分〜十数分かかります。画面を閉じても、あとでこのページを開けば続きから受け取れます。`);
    setProgress(s.progress ?? null);
    await sleep(5000);
  }
}

async function receive(id) {
  const s = await watch(id);
  setStatus('完成動画を受け取っています');
  setProgress(null);
  const results = [];
  for (const o of OUTPUTS) {
    const r = await fetch(s.outputs[o.name]);
    if (!r.ok) throw new Error(`完成動画を受け取れませんでした（${r.status}）`);
    const blob = await r.blob();
    if (await hasLocation(blob)) throw new Error('完成動画に位置情報が残っていたため、受け取りを取り消しました');
    results.push({ ...o, blob });
  }
  localStorage.removeItem(JOB_KEY);
  results.forEach(offer);
}

async function busy(fn) {
  $('go').disabled = true;
  const wake = navigator.wakeLock?.request('screen').catch(() => null);
  try { await fn(); } catch (e) {
    console.error(e);
    // 合言葉の誤り・通信切れ以外（失敗・消えた・位置情報で取り消し）は、次に開いたとき追い直さない
    if (e.status !== 401 && !(e instanceof TypeError)) localStorage.removeItem(JOB_KEY);
    setStatus(`止まりました: ${e.message}`, true);
  } finally {
    setProgress(null);
    $('go').disabled = !$('video').files[0];
    (await wake)?.release();
  }
}

$('video').addEventListener('change', () => { $('go').disabled = !$('video').files[0]; });
$('pass').addEventListener('change', () => localStorage.setItem(PASS_KEY, $('pass').value.trim()));

$('go').addEventListener('click', () => busy(async () => {
  const file = $('video').files[0];
  const lines = $('lyrics').value.split('\n').map((s) => s.trim()).filter(Boolean);
  const choice = document.querySelector('input[name=bg]:checked').value;
  const bgFile = choice === 'photo' ? $('bgfile').files[0] : null;
  if (!$('pass').value.trim()) throw new Error('合言葉を入れてください');
  if (choice === 'photo' && !bgFile) throw new Error('背景の写真を選んでください');
  $('out').replaceChildren();

  setStatus('位置情報を確認しています');
  const hadLoc = await hasLocation(file);
  const job = await api('', {});
  localStorage.setItem(JOB_KEY, job.job_id);
  await upload(job.upload.video, file, '動画');
  if (bgFile) await upload(job.upload.bg, bgFile, '背景の写真');
  setProgress(null);
  setStatus('処理を頼んでいます');
  await api(`/${job.job_id}/run`, {
    background: bgFile ? { image: true } : { preset: choice }, lyrics: lines,
    keep_mic: $('keepmic').checked, mode: $('mode').value,
  });
  await receive(job.job_id);
  const notes = ['できました。下のボタンから写真に保存、または各SNSに共有できます。', '送った動画と完成動画は、クラウドから3日以内に自動で消えます。'];
  if (hadLoc) notes.push('元の動画には位置情報が入っていましたが、完成動画には入っていません。');
  setStatus(notes.join('\n'));
}));

// 前回の処理が途中なら（画面を閉じた・電話が来た等）、続きを受け取る
const pending = localStorage.getItem(JOB_KEY);
if (pending) busy(async () => {
  setStatus('前回の処理の続きを確認しています');
  await receive(pending);
  setStatus('前回の分ができました。下のボタンから保存・共有できます。');
});
