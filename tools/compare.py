"""人物切り抜きモデルを同じ動画で並べて比べ、0.1秒ごとのタイムライン画像を書き出す（パソコン用の検証道具）。

使い方:  tools/.venv/Scripts/python tools/compare.py debug/動画.mp4 [--start 0] [--dur 10]
出力:    debug/out/<動画名>_<開始秒>s_p1.jpg ...（1枚=5秒。列は1秒ずつ、各列の中は上→下に0.1秒ずつ）
各組の並び: 元 | モデル1 | モデル2 | ...  （後処理はアプリと同じ: 迷う画素は前のコマを維持＋内側の穴埋め）
"""
import argparse
import os
import pathlib
import shutil
import subprocess
import tempfile
import time

import cv2
import numpy as np
import imageio_ffmpeg
import onnxruntime as ort
import mediapipe as mp
from mediapipe.tasks.python import BaseOptions, vision

ROOT = pathlib.Path(__file__).resolve().parent
MODELS = ROOT / 'models'
SEG_SIZE = 640  # アプリと同じ: 長辺640pxにしてから推論
CW, CH = 72, 128  # タイムラインの1コマの大きさ


class MediaPipeSeg:
    def __init__(self, file, person_is_one_minus_bg):
        opts = vision.ImageSegmenterOptions(
            base_options=BaseOptions(model_asset_path=str(MODELS / file)),
            running_mode=vision.RunningMode.VIDEO, output_confidence_masks=True, output_category_mask=False)
        self.seg = vision.ImageSegmenter.create_from_options(opts)
        self.inv = person_is_one_minus_bg

    def __call__(self, rgb, ts_ms):
        r = self.seg.segment_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts_ms)
        m = np.squeeze(r.confidence_masks[0 if self.inv else -1].numpy_view()).astype(np.float32)
        return 1 - m if self.inv else m


class RVM:
    """Robust Video Matting: 前のコマの状態(r1〜r4)を次のコマに引き継ぐ動画専用モデル"""
    def __init__(self, file='rvm_mobilenetv3_fp32.onnx', ratio=0.5):
        self.s = ort.InferenceSession(str(MODELS / file), providers=['CPUExecutionProvider'])
        self.rec = [np.zeros((1, 1, 1, 1), np.float32)] * 4
        self.ratio = np.array([ratio], np.float32)

    def __call__(self, rgb, ts_ms):
        src = (rgb.astype(np.float32) / 255).transpose(2, 0, 1)[None]
        feed = {'src': src, 'downsample_ratio': self.ratio, **{f'r{i + 1}i': r for i, r in enumerate(self.rec)}}
        pha, *self.rec = self.s.run(['pha', 'r1o', 'r2o', 'r3o', 'r4o'], feed)
        return pha[0, 0]


class BiRefNet:
    """高精度の切り抜き（1コマずつ・前後のつながりは見ない）。GPU(torch)で動かす。iPhoneでは重すぎる想定"""
    def __init__(self, repo='ZhengPeng7/BiRefNet-portrait', size=1024):
        REV = 'b6561965a70070d9143fd9e558f6ca3c481510db'  # 中身を確認した版に固定（外部コードを実行するため）
        import torch
        from transformers import AutoModelForImageSegmentation
        self.torch, self.size = torch, size
        self.m = AutoModelForImageSegmentation.from_pretrained(repo, revision=REV, trust_remote_code=True).cuda().eval().half()
        self.mean = torch.tensor([0.485, 0.456, 0.406], device='cuda').view(1, 3, 1, 1)
        self.std = torch.tensor([0.229, 0.224, 0.225], device='cuda').view(1, 3, 1, 1)

    def __call__(self, rgb, ts_ms):
        torch = self.torch
        x = torch.from_numpy(cv2.resize(rgb, (self.size, self.size))).cuda().permute(2, 0, 1)[None].float() / 255
        with torch.no_grad():
            pred = self.m(((x - self.mean) / self.std).half())[-1].sigmoid()
        return pred[0, 0].float().cpu().numpy()


CTX = {}  # 動画全体を先に処理するモデル(SAM2)用: 元動画のパス・開始秒・長さ


def resize_long(bgr):
    h, w = bgr.shape[:2]
    k = SEG_SIZE / max(h, w)
    return cv2.resize(bgr, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)


class SAM2Track:
    """SAM2: 1コマ目の人物の形を渡し、区間全体で同じ人を追い続ける（前後のつながりを強く使う）。
    比較のため区間を先にまとめて処理し、__call__ では1コマずつ結果を返す"""
    def __init__(self, seed_model='multiclass', cfg='configs/sam2.1/sam2.1_hiera_l.yaml', ckpt='sam2.1_hiera_large.pt'):
        import torch
        from sam2.build_sam import build_sam2_video_predictor
        d = pathlib.Path(tempfile.mkdtemp(prefix='sam2_'))
        cap = cv2.VideoCapture(CTX['src'])
        cap.set(cv2.CAP_PROP_POS_MSEC, CTX['start'] * 1000)
        first, n = None, 0
        while True:
            ok, bgr = cap.read()
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not ok or t > CTX['start'] + CTX['dur']:
                break
            small = resize_long(bgr)
            cv2.imwrite(str(d / f'{n:05d}.jpg'), small, [cv2.IMWRITE_JPEG_QUALITY, 95])
            first = small if first is None else first
            n += 1
        cap.release()
        # 1コマ目の人物の形は別モデルで自動で作る（人が手で指定する必要はない）。multiclassだとマイクまで含むことがある
        rgb0 = np.ascontiguousarray(cv2.cvtColor(first, cv2.COLOR_BGR2RGB))
        seeder = BiRefNet() if seed_model == 'birefnet' else MediaPipeSeg('selfie_multiclass.tflite', True)
        seed = cv2.resize(seeder(rgb0, 0), (first.shape[1], first.shape[0])) > 0.5
        t0 = time.perf_counter()
        pred = build_sam2_video_predictor(cfg, str(MODELS / ckpt), device='cuda')
        self.masks = [None] * n
        with torch.inference_mode(), torch.autocast('cuda', dtype=torch.bfloat16):
            st = pred.init_state(video_path=str(d), offload_video_to_cpu=True)
            pred.add_new_mask(st, frame_idx=0, obj_id=1, mask=seed)
            for fi, _, logits in pred.propagate_in_video(st):
                self.masks[fi] = torch.sigmoid(logits[0, 0].float()).cpu().numpy()
        self.pre_ms = (time.perf_counter() - t0) * 1000 / max(1, n)
        shutil.rmtree(d, ignore_errors=True)
        self.i = 0

    def __call__(self, rgb, ts_ms):
        m = self.masks[min(self.i, len(self.masks) - 1)]
        self.i += 1
        return m if m is not None else np.zeros(rgb.shape[:2], np.float32)


class Fusion:
    """BiRefNet（輪郭が細かい）と SAM2（前後のつながりで安定）の平均"""
    def __init__(self):
        self.b, self.s = BiRefNet(), SAM2Track('birefnet')
        self.pre_ms = self.s.pre_ms

    def __call__(self, rgb, ts_ms):
        s = self.s(rgb, ts_ms)
        return (cv2.resize(self.b(rgb, ts_ms), (s.shape[1], s.shape[0])) + s) / 2


MODEL_SET = {
    'selfie(v6)': lambda: MediaPipeSeg('selfie.tflite', False),
    'multiclass(v8)': lambda: MediaPipeSeg('selfie_multiclass.tflite', True),
    'RVM': lambda: RVM(),
    'RVM-large': lambda: RVM('rvm_resnet50_fp32.onnx'),
    'BiRefNet': lambda: BiRefNet(),
    'SAM2': lambda: SAM2Track(),
    'SAM2-bseed': lambda: SAM2Track('birefnet'),
    'Fusion': lambda: Fusion(),
}
DEFAULT_MODELS = 'multiclass(v8),RVM,RVM-large,BiRefNet'


def fill_holes(on):
    """上・左・右の端につながらない背景＝内側の穴を黒にする（アプリの mask.js と同じ考え方）"""
    n, lab = cv2.connectedComponents((on == 0).astype(np.uint8), connectivity=4)
    edge = np.unique(np.concatenate([lab[0], lab[:, 0], lab[:, -1]]))
    on[(on == 0) & ~np.isin(lab, edge)] = 1
    return on


class Post:
    """アプリと同じ後処理。flicker = 前のコマから入れ替わった画素の割合(%)"""
    def __init__(self):
        self.keep = None
        self.last = None

    def __call__(self, prob):
        if self.keep is None:
            self.keep = np.zeros(prob.shape, np.uint8)
            self.last = np.zeros(prob.shape, np.uint8)
        self.keep = np.where(prob > 0.65, 1, np.where(prob < 0.35, 0, self.keep)).astype(np.uint8)
        on = fill_holes(self.keep.copy())
        flicker = float((on != self.last).mean() * 100)
        self.last = on
        return on, flicker


def thumb(img):
    h, w = img.shape[:2]
    f = min(CW / w, CH / h)
    small = cv2.resize(img, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA)
    out = np.full((CH, CW, 3), 34, np.uint8)
    y, x = (CH - small.shape[0]) // 2, (CW - small.shape[1]) // 2
    out[y:y + small.shape[0], x:x + small.shape[1]] = small
    return out


def silhouette(on, bg):
    out = bg.copy()
    out[on.astype(bool)] = 0
    return out


def gradient(h, w):
    t = np.linspace(0, 1, h)[:, None, None]
    top, bottom = np.array([56, 22, 43]), np.array([138, 211, 255])  # BGR: 紫→オレンジ
    return np.broadcast_to((top * (1 - t) + bottom * t).astype(np.uint8), (h, w, 3)).copy()


def put(img, text, xy, scale=0.38, color=(255, 255, 255)):
    cv2.putText(img, text, xy, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--start', type=float, default=0)
    ap.add_argument('--dur', type=float, default=10)
    ap.add_argument('--step', type=float, default=0.1)
    ap.add_argument('--models', default=DEFAULT_MODELS, help='候補: ' + ','.join(MODEL_SET))
    ap.add_argument('--no-video', action='store_true', help='比較動画(mp4)を作らない')
    a = ap.parse_args()

    src = a.video
    if not src.isascii():  # WindowsのOpenCVは日本語の入ったパスを開けないので、英数字名の一時ファイルにコピーして読む
        fd, tmp = tempfile.mkstemp(suffix=pathlib.Path(src).suffix, prefix='compare_src_')  # 同時実行でも重ならない名前
        os.close(fd)
        shutil.copyfile(src, tmp)
        src = tmp
    CTX.update(src=src, start=a.start, dur=a.dur)

    names = a.models.split(',')
    models = {n: MODEL_SET[n]() for n in names}
    posts = {n: Post() for n in names}
    stats = {n: {'ms': 0.0, 'flicker': 0.0} for n in names}
    cap = cv2.VideoCapture(src)
    if not cap.isOpened():
        raise SystemExit(f'動画を開けません: {a.video}')
    cap.set(cv2.CAP_PROP_POS_MSEC, a.start * 1000)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    out_dir = pathlib.Path(a.video).resolve().parent / 'out'
    out_dir.mkdir(exist_ok=True)
    stem = f'{pathlib.Path(a.video).stem}_{a.start:g}s'
    ff = None  # 比較動画: 元｜各モデル を横に並べ、元の音を付けてH.264で書き出す（iPhoneでも再生できる形式）
    rows, frames, next_t, bg = [], 0, a.start, None
    while True:
        ok, bgr = cap.read()
        t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
        if not ok or t > a.start + a.dur:
            break
        h, w = bgr.shape[:2]
        k = SEG_SIZE / max(h, w)
        small = cv2.resize(bgr, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)
        rgb = np.ascontiguousarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
        if bg is None:
            bg = gradient(*small.shape[:2])
        frames += 1
        cells = []
        for n in names:
            t0 = time.perf_counter()
            prob = models[n](rgb, int(t * 1000) + frames)  # VIDEOモードは時刻が増え続ける必要がある
            on, fl = posts[n](cv2.resize(prob, (small.shape[1], small.shape[0])))
            stats[n]['ms'] += (time.perf_counter() - t0) * 1000
            if frames > 1:
                stats[n]['flicker'] += fl
            cells.append((silhouette(on, bg), fl))
        if not a.no_video:
            panels = [small.copy()] + [s.copy() for s, _ in cells]
            for label, pnl in zip(['source'] + names, panels):
                put(pnl, label, (8, 22), 0.6)
            frame = np.hstack(panels)
            frame = frame[:frame.shape[0] // 2 * 2, :frame.shape[1] // 2 * 2]  # H.264は縦横が偶数である必要
            if ff is None:
                ff = subprocess.Popen([
                    imageio_ffmpeg.get_ffmpeg_exe(), '-y', '-loglevel', 'error',
                    '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{frame.shape[1]}x{frame.shape[0]}', '-r', f'{fps}', '-i', '-',
                    '-ss', f'{a.start}', '-t', f'{a.dur}', '-i', src, '-map', '0:v', '-map', '1:a?',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '20', '-c:a', 'aac', '-shortest',
                    str(out_dir / f'{stem}.mp4')], stdin=subprocess.PIPE)
            ff.stdin.write(frame.tobytes())
        if t >= next_t:
            rows.append((t, thumb(small), [(thumb(s), fl) for s, fl in cells]))
            next_t = (np.floor(t / a.step + 1e-6) + 1) * a.step
    cap.release()
    if ff:
        ff.stdin.close()
        ff.wait()
        print(out_dir / f'{stem}.mp4')
    if not rows:
        raise SystemExit('指定の区間にコマがありません')

    G, LH, TOP, PER_COL, COLS = 3, 13, 58, 10, 5
    group_w = CW * (len(names) + 1) + G * len(names) + 12
    header = '  '.join(f'[{i + 1}]{n}: {stats[n]["ms"] / frames + getattr(models[n], "pre_ms", 0):.0f}ms/frame flicker {stats[n]["flicker"] / max(1, frames - 1):.2f}%'
                       for i, n in enumerate(names))
    per_page = PER_COL * COLS
    for p in range(0, len(rows), per_page):
        part = rows[p:p + per_page]
        sheet = np.full((TOP + PER_COL * (CH + LH), COLS * group_w + 10, 3), 34, np.uint8)
        put(sheet, f'{stem} page {p // per_page + 1}  time: down within column, columns left->right (1 col = 1s)  order: [0]source then models', (8, 18), 0.45)
        put(sheet, header, (8, 40), 0.42)
        for i, (t, src, cells) in enumerate(part):
            x, y = 8 + (i // PER_COL) * group_w, TOP + (i % PER_COL) * (CH + LH)
            sheet[y:y + CH, x:x + CW] = src
            put(sheet, f'{t:.1f}s', (x, y + CH + 10), 0.35)
            for j, (img, fl) in enumerate(cells):
                xx = x + (j + 1) * (CW + G)
                sheet[y:y + CH, xx:xx + CW] = img
                put(sheet, f'{fl:.1f}%', (xx, y + CH + 10), 0.33, (107, 207, 255) if fl > 3 else (255, 255, 255))
        path = out_dir / f'{stem}_p{p // per_page + 1}.jpg'
        cv2.imencode('.jpg', sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tofile(str(path))  # 日本語パス対応
        print(path)
    print(header)


if __name__ == '__main__':
    main()
