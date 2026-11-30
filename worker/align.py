"""歌詞の各行が何秒から何秒に歌われているかを、音声認識の結果と突き合わせて決める。
アプリの `align.js` と同じ考え方（テストも同じ内容: test_align.py）。

lines: 歌詞の行 / segments: [{"start", "end", "text"}] / duration: 曲の長さ(秒)
戻り値: [{"text", "start", "end"}]
"""
import re
import unicodedata

_KEEP = re.compile(r'[^\w]|_', re.UNICODE)  # 文字と数字以外（記号・空白）を落とす


def norm(s):
    s = unicodedata.normalize('NFKC', s)
    s = ''.join(chr(ord(c) - 0x60) if 0x30A1 <= ord(c) <= 0x30F6 else c for c in s)  # カタカナ→ひらがな
    return _KEEP.sub('', s).lower()


def align_lyrics(lines, segments, duration):
    t_chars, t_times = [], []
    for s in segments:
        t = norm(s['text'])
        for i, c in enumerate(t):
            t_chars.append(c)
            t_times.append(s['start'] + (s['end'] - s['start']) * i / len(t))
    l_chars, l_line = [], []
    for li, line in enumerate(lines):
        for c in norm(line):
            l_chars.append(c)
            l_line.append(li)

    # 最長共通部分列で、歌詞の文字と認識結果の文字を順番どおりに対応づける
    n, m = len(l_chars), len(t_chars)
    dp = [[0] * (m + 1) for _ in range(n + 1)]  # shortcut: n*m の表。歌詞・認識とも数千文字までを想定
    for i in range(1, n + 1):
        a, row, prev = l_chars[i - 1], dp[i], dp[i - 1]
        for j in range(1, m + 1):
            row[j] = prev[j - 1] + 1 if a == t_chars[j - 1] else max(prev[j], row[j - 1])
    first = [None] * len(lines)
    last = [None] * len(lines)
    i, j = n, m
    while i > 0 and j > 0:
        if l_chars[i - 1] == t_chars[j - 1]:
            li, t = l_line[i - 1], t_times[j - 1]
            first[li] = t
            if last[li] is None:
                last[li] = t
            i, j = i - 1, j - 1
        elif dp[i - 1][j] >= dp[i][j - 1]:
            i -= 1
        else:
            j -= 1

    starts = first[:]
    known = [k for k, s in enumerate(starts) if s is not None]
    length = [max(1, len(norm(x))) for x in lines]

    def fill(a, b, t_from, t_to):  # a..b-1 を t_from..t_to に文字数で按分
        total = sum(length[a:b]) or 1
        acc = 0
        for k in range(a, b):
            starts[k] = t_from + (t_to - t_from) * acc / total
            acc += length[k]

    if not lines:
        return []
    if not known:
        a = segments[0]['start'] if segments else 0
        b = segments[-1]['end'] if segments else duration
        fill(0, len(lines), a, b)
    else:
        k0, kn = known[0], known[-1]
        if k0 > 0:
            fill(0, k0, max(0, starts[k0] - 3 * k0), starts[k0])
        for q in range(len(known) - 1):
            a, b = known[q], known[q + 1]
            if b - a > 1:
                fill(a + 1, b, last[a] if last[a] is not None else starts[a], starts[b])
        if kn < len(lines) - 1:
            fill(kn + 1, len(lines), (last[kn] if last[kn] is not None else starts[kn]) + 1, duration)

    out = []
    for k, text in enumerate(lines):
        nxt = starts[k + 1] if k + 1 < len(lines) else duration
        sung_end = last[k] + 1.5 if last[k] is not None else nxt
        end = min(nxt, max(sung_end, starts[k] + 3)) if nxt - starts[k] > 6 else nxt
        out.append({'text': text, 'start': starts[k], 'end': end})
    return out
