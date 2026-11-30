"""短い動画で3つの速さ（quality / standard / fast）が通るかを1プロセスで順に確かめる（重い計測はしない）。

  python worker/bench_modes_short.py 数秒の動画.mp4 [--chunk 50]

確かめること: 全コマが出力される / 区切りのつなぎ目でも落ちない / 進み具合が区切りの途中でも届き、減らない /
standard・fast の人物の形が quality とどれくらい違うか（変化した画素の割合）。
"""
import argparse
import json
import pathlib
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pipeline  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument('video')
ap.add_argument('--chunk', type=int, default=50, help='区切りを小さくして、つなぎ目を短い動画でも通す')
a = ap.parse_args()
pipeline.CHUNK = a.chunk
pipeline.load()
orig_fill = pipeline.fill_holes
masks, result = {}, {}
for mode in pipeline.MODES:
    got, prog = [], []
    pipeline.fill_holes = lambda on: got.append(orig_fill(on)) or got[-1]  # 出力されるコマの形だけが通る
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as d:
        res = pipeline.run(a.video, d, progress=lambda s, p: prog.append((round(time.perf_counter() - t0, 1), s, round(p, 3))), mode=mode)
    vid = [p for _, s, p in prog if s == 'video']
    assert res['frames'] == len(got), (res['frames'], len(got))
    assert vid == sorted(vid) and vid[0] == 0 and vid[-1] == 1.0, vid  # 0 から始まり、減らずに 1 で終わる
    masks[mode] = np.stack(got).astype(bool)
    result[mode] = {'frames': res['frames'], 'sec_per_frame': res['stats']['sec_per_frame'],
                    'video_progress_calls': len(vid), 'progress': [x for x in prog if x[1] == 'video'][:6]}
for mode in ('standard', 'fast'):
    d = (masks[mode] != masks['quality']).mean(axis=(1, 2)) * 100
    result[mode]['vs_quality_changed_pct'] = {'mean': round(float(d.mean()), 3), 'max': round(float(d.max()), 3)}
assert len({m.shape for m in masks.values()}) == 1
print(json.dumps(result, ensure_ascii=False, indent=1))
print('SHORT OK')
