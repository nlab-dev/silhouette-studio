"""pipeline.run() の段階別の時間を測り、人物マスク（エンコーダに渡す直前の縦コマから復元）を保存する。

  python worker/bench_pipeline.py 動画.mp4 --tag after [--module 別の pipeline.py] [--masks]
  python worker/bench_pipeline.py --compare a.npz b.npz --frames-out 出力フォルダ

段階: decode(読み込み) / birefnet / sam2(JPEG 書き出しを除く) / jpeg / fill(穴埋め) / encode_wait(ffmpeg 待ち) / compose(残り＝合成など)
歌詞(Whisper)は測らない（歌詞なしで回す）。
"""
import argparse
import importlib.util
import json
import pathlib
import subprocess
import sys
import time
from collections import defaultdict

import cv2
import numpy as np
import torch

HERE = pathlib.Path(__file__).resolve().parent
T = defaultdict(float)


def timed(name, fn):
    def w(*a, **k):
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            T[name] += time.perf_counter() - t
    return w


def timed_gen(name, fn):
    def w(*a, **k):
        it = fn(*a, **k)
        while True:
            t = time.perf_counter()
            try:
                x = next(it)
            except StopIteration:
                T[name] += time.perf_counter() - t
                return
            T[name] += time.perf_counter() - t
            yield x
    return w


class Stdin:
    def __init__(self, raw, on_frame):
        self.raw, self.on_frame = raw, on_frame

    def write(self, b):
        if self.on_frame:
            t = time.perf_counter()
            self.on_frame(b)
            T['_capture'] += time.perf_counter() - t
        t = time.perf_counter()
        self.raw.write(b)
        T['encode_wait'] += time.perf_counter() - t

    def close(self):
        t = time.perf_counter()
        self.raw.close()
        T['encode_wait'] += time.perf_counter() - t


class Proc:
    def __init__(self, p, on_frame):
        self.p, self.stdin = p, Stdin(p.stdin, on_frame)

    def __getattr__(self, k):  # errf / returncode など、pipeline.finish() が見るものは元の Popen へ
        return getattr(self.p, k)

    def wait(self):
        t = time.perf_counter()
        r = self.p.wait()
        T['encode_wait'] += time.perf_counter() - t
        return r


def load_module(path):
    sys.path.insert(0, str(HERE))  # align.py
    spec = importlib.util.spec_from_file_location('pipeline_under_test', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def bench(a):
    P = load_module(a.module)
    P.load()
    pathlib.Path(a.out).mkdir(parents=True, exist_ok=True)
    # マスクはメモリに貯めず、1コマずつディスクへ足していく（1コマ 1080x1920/8 = 259KB）
    mf = open(pathlib.Path(a.out) / f'masks_{a.tag}.bin', 'wb') if a.masks else None
    bg = P.background(1080, 1920, '夕焼け').astype(np.int32).sum(-1)

    def capture(b):  # 縦の出力コマ（歌詞なし）→ 人物＝背景より半分以上暗い画素
        f = np.frombuffer(b, np.uint8).reshape(1920, 1080, 3).astype(np.int32).sum(-1)
        mf.write(np.packbits(f * 2 < bg).tobytes())

    for name in ('birefnet', 'birefnet_batch', 'sam2_chunk', 'fill_holes'):
        if hasattr(P, name):
            setattr(P, name, timed(name, getattr(P, name)))
    P.read_frames = timed_gen('decode', P.read_frames)
    orig_imwrite = cv2.imwrite
    cv2.imwrite = timed('jpeg', orig_imwrite)
    orig_enc = P.encoder

    def enc(src, out, w, h, *rest):
        return Proc(orig_enc(src, out, w, h, *rest), capture if (a.masks and h > w) else None)
    P.encoder = enc

    gpu = lambda: subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,memory.used', '--format=csv,noheader'], capture_output=True, text=True).stdout.strip()
    gpu_before = gpu()  # 他の処理が GPU を使っていないかの記録
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    kw = {}
    if a.mode_def:  # 試作のモードをその場で足して測る
        P.MODES['trial'] = {**P.MODES['quality'], **json.loads(a.mode_def)}
        kw['mode'] = 'trial'
    elif a.mode:
        kw['mode'] = a.mode
    prog = []
    res = P.run(a.video, a.out, '夕焼け', None, [], progress=lambda s, p: prog.append((round(time.perf_counter() - t0, 1), s, round(p, 3))), **kw)
    wall = time.perf_counter() - t0 - T['_capture']
    n = res['frames']
    st = {'birefnet': T['birefnet'] + T['birefnet_batch'], 'sam2': T['sam2_chunk'] - T['jpeg'], 'jpeg': T['jpeg'],
          'fill': T['fill_holes'], 'decode': T['decode'], 'encode_wait': T['encode_wait']}
    st['compose'] = wall - sum(st.values())
    out = {'tag': a.tag, 'frames': n, 'wall_s': round(wall, 2), 'sec_per_frame': round(wall / n, 4),
           'per_frame_ms': {k: round(v / n * 1000, 1) for k, v in st.items()},
           'gpu_before': gpu_before, 'peak_vram_gb': round(torch.cuda.max_memory_allocated() / 1e9, 2), 'files': res['files'], 'progress_calls': len(prog), 'first_progress': prog[:5]}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if mf:
        mf.close()


def open_masks(p):  # .bin は読み込まずにファイルのまま使う（古い .npz も読める）
    if p.endswith('.npz'):
        return np.load(p)['m']
    return np.memmap(p, np.uint8, 'r').reshape(-1, 1080 * 1920 // 8)


def compare(a):
    x, y = (open_masks(p) for p in a.compare)
    n = min(len(x), len(y))
    print('frames', len(x), len(y))
    diff = np.array([np.unpackbits(x[i] ^ y[i]).sum() for i in range(n)]) / (1080 * 1920)
    area = np.array([np.unpackbits(x[i]).sum() for i in range(n)]) / (1080 * 1920)
    print(json.dumps({'mean_changed_pct': round(diff.mean() * 100, 4), 'max_changed_pct': round(diff.max() * 100, 4),
                      'p99_changed_pct': round(float(np.percentile(diff, 99)) * 100, 4),
                      'mean_person_area_pct': round(area.mean() * 100, 2), 'worst_frame': int(diff.argmax())}))
    if a.frames_out:  # 目視用: 左=変更前 / 中=変更後 / 右=違い(赤=前だけ, 緑=後だけ)
        d = pathlib.Path(a.frames_out)
        d.mkdir(parents=True, exist_ok=True)
        big = list(np.argsort(-diff)[:6])  # 差の大きいコマ上位6つも出す
        for i in sorted({0, n // 3, 2 * n // 3, n - 1, *map(int, big)}):
            p, q = (np.unpackbits(m[i]).reshape(1920, 1080).astype(bool) for m in (x, y))
            v = np.zeros((1920, 1080, 3), np.uint8)
            v[p & ~q] = (0, 0, 255)
            v[q & ~p] = (0, 255, 0)
            v[p & q] = (90, 90, 90)
            img = np.hstack([np.where(p[..., None], 0, 255).repeat(3, -1), np.where(q[..., None], 0, 255).repeat(3, -1), v]).astype(np.uint8)
            cv2.imencode('.jpg', cv2.resize(img, None, fx=0.4, fy=0.4))[1].tofile(str(d / f'f{i:05d}_diff{diff[i] * 100:.3f}pct.jpg'))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('video', nargs='?')
    ap.add_argument('--module', default=str(HERE / 'pipeline.py'))
    ap.add_argument('--tag', default='run')
    ap.add_argument('--out', default=str(HERE.parent / 'debug' / 'bench'))
    ap.add_argument('--masks', action='store_true')
    ap.add_argument('--mode', help='quality / max（pipeline.MODES）')
    ap.add_argument('--mode-def', help='試作モードの JSON（例: {"birefnet_step": 2, "sam2_step": 2}。0=そのモデルを使わない）')
    ap.add_argument('--compare', nargs=2)
    ap.add_argument('--frames-out')
    a = ap.parse_args()
    a.out = str(pathlib.Path(a.out) / a.tag)
    compare(a) if a.compare else bench(a)
