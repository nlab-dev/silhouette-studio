// 歌詞の各行が「何秒から何秒に歌われているか」を、音声認識の結果と突き合わせて決める。
// lines: 歌詞の行の配列 / segments: [{start, end, text}]（音声認識の区間） / duration: 曲の長さ(秒)
// 戻り値: [{text, start, end}]

const norm = (s) =>
  s.normalize('NFKC')
    .replace(/[ァ-ヶ]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0x60)) // カタカナ→ひらがな
    .replace(/[^\p{L}\p{N}]/gu, '') // 記号・空白を除く
    .toLowerCase();

export function alignLyrics(lines, segments, duration) {
  // 認識結果の1文字ずつに時刻を割り振る（区間内で等間隔）
  const tChars = [], tTimes = [];
  for (const s of segments) {
    const t = norm(s.text);
    for (let i = 0; i < t.length; i++) {
      tChars.push(t[i]);
      tTimes.push(s.start + ((s.end - s.start) * i) / t.length);
    }
  }
  const lChars = [], lLine = [];
  lines.forEach((line, li) => { for (const c of norm(line)) { lChars.push(c); lLine.push(li); } });

  // 最長共通部分列で、歌詞の文字と認識結果の文字を順番どおりに対応づける
  const n = lChars.length, m = tChars.length;
  const dp = new Uint16Array((n + 1) * (m + 1)); // shortcut: 歌詞・認識とも約8000文字まで（メモリ n*m*2バイト）。超える曲が出たら区切って処理する
  const W = m + 1;
  for (let i = 1; i <= n; i++)
    for (let j = 1; j <= m; j++)
      dp[i * W + j] = lChars[i - 1] === tChars[j - 1]
        ? dp[(i - 1) * W + j - 1] + 1
        : Math.max(dp[(i - 1) * W + j], dp[i * W + j - 1]);
  const first = lines.map(() => null), last = lines.map(() => null);
  for (let i = n, j = m; i > 0 && j > 0;) {
    if (lChars[i - 1] === tChars[j - 1]) {
      const li = lLine[i - 1], t = tTimes[j - 1];
      first[li] = t; // 後ろから辿るので、最後に入るのが行の最初の文字
      if (last[li] === null) last[li] = t;
      i--; j--;
    } else if (dp[(i - 1) * W + j] >= dp[i * W + j - 1]) i--;
    else j--;
  }

  // 1文字も対応しなかった行は、前後の行の間を文字数で按分する
  const starts = first.slice();
  const known = starts.map((s, i) => (s === null ? -1 : i)).filter((i) => i >= 0);
  const len = lines.map((l) => Math.max(1, norm(l).length));
  if (known.length === 0) {
    // 認識が全く合わなかった: 歌の区間全体に均等配置
    const a = segments[0]?.start ?? 0, b = segments.at(-1)?.end ?? duration;
    const total = len.reduce((x, y) => x + y, 0);
    let acc = 0;
    lines.forEach((_, i) => { starts[i] = a + ((b - a) * acc) / total; acc += len[i]; });
  } else {
    const fill = (from, to, tFrom, tTo) => { // from..to-1 を tFrom..tTo に按分
      const total = len.slice(from, to).reduce((x, y) => x + y, 0) || 1;
      let acc = 0;
      for (let i = from; i < to; i++) { starts[i] = tFrom + ((tTo - tFrom) * acc) / total; acc += len[i]; }
    };
    const k0 = known[0], kN = known.at(-1);
    if (k0 > 0) fill(0, k0, Math.max(0, starts[k0] - 3 * k0), starts[k0]);
    for (let q = 0; q < known.length - 1; q++) {
      const a = known[q], b = known[q + 1];
      if (b - a > 1) fill(a + 1, b, last[a] ?? starts[a], starts[b]);
    }
    if (kN < lines.length - 1) fill(kN + 1, lines.length, (last[kN] ?? starts[kN]) + 1, duration);
  }

  // 終わりの時刻: 次の行の開始まで。ただし間奏などで長く空くときは早めに消す
  return lines.map((text, i) => {
    const next = i + 1 < lines.length ? starts[i + 1] : duration;
    const sungEnd = last[i] !== null ? last[i] + 1.5 : next;
    return { text, start: starts[i], end: next - starts[i] > 6 ? Math.min(next, Math.max(sungEnd, starts[i] + 3)) : next };
  });
}
