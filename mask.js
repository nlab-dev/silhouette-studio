// シルエットの「穴」を埋める。on: 1=黒く塗る / 0=背景 の配列（w*h）。その場で書き換える。
// 画面の上・左・右の端から背景伝いにたどり着けない背景＝輪郭の内側の穴なので、黒にする（顔の明るい部分が透けるのを防ぐ）
// 下の端は起点にしない: 人物は画面の下へ続いているので、下端にだけ接する隙間（白い襟の欠けなど）も穴として埋める
export function fillHoles(on, w, h, seen = new Uint8Array(w * h), queue = new Int32Array(w * h)) {
  seen.fill(0);
  let head = 0, tail = 0;
  const push = (i) => { if (!on[i] && !seen[i]) { seen[i] = 1; queue[tail++] = i; } };
  for (let x = 0; x < w; x++) push(x);
  for (let y = 0; y < h; y++) { push(y * w); push(y * w + w - 1); }
  while (head < tail) {
    const i = queue[head++], x = i % w;
    if (x > 0) push(i - 1);
    if (x < w - 1) push(i + 1);
    if (i >= w) push(i - w);
    if (i < (h - 1) * w) push(i + w);
  }
  for (let i = 0; i < on.length; i++) if (!on[i] && !seen[i]) on[i] = 1;
  return on;
}
