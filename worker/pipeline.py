"""歌の動画 → シルエット動画（縦・横の2本）を作る本体。RunPod のハンドラからも手元からも呼べる。

処理の流れ:
  1. 音声を取り出し、Whisper(large-v3-turbo) で歌詞の時刻を推定 → 貼られた歌詞と突き合わせ（align.py）
  2. 映像を一定間隔のコマに直して読み、区切り（CHUNK コマ）ごとに
     BiRefNet（輪郭が細かい） と SAM2（前後のつながりで安定） の平均で人物の形を出す
     ＝ PC での比較（tools/compare.py の Fusion）で一番良かった方式
  3. 人物を真っ黒に塗り、背景と歌詞を重ねて、元の音を付けて H.264 で書き出す（元の映像は一切描かない）

手元での使い方:
  python worker/pipeline.py in.mp4 --out outdir [--bg 夕焼け | --bg-image 画像] [--lyrics 歌詞.txt]
"""
import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import time

import cv2
import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from align import align_lyrics

HERE = pathlib.Path(__file__).resolve().parent
MODEL_DIR = pathlib.Path(os.environ.get('MODEL_DIR', HERE.parent / 'tools' / 'models'))
BIREFNET_REPO, BIREFNET_REV = 'ZhengPeng7/BiRefNet-portrait', 'b6561965a70070d9143fd9e558f6ca3c481510db'
WHISPER_REPO = 'openai/whisper-large-v3-turbo'
SAM2_CFG, SAM2_CKPT = 'configs/sam2.1/sam2.1_hiera_l.yaml', 'sam2.1_hiera_large.pt'
SEG_LONG = 1024   # 人物の形を計算する画像の長辺(px)
CHUNK = 240       # SAM2 を区切って回すコマ数（全コマを一度に載せるとメモリが足りない）
OUTPUTS = {'tate': (1080, 1920), 'yoko': (1920, 1080)}
FONTS = ['/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc', 'C:/Windows/Fonts/YuGothB.ttc', 'C:/Windows/Fonts/meiryob.ttc']
DEV = 'cuda'


def ffmpeg_exe():
    exe = shutil.which('ffmpeg')
    if exe:
        return exe
    import imageio_ffmpeg  # 手元(Windows)用。Docker では apt の ffmpeg を使う
    return imageio_ffmpeg.get_ffmpeg_exe()


FFMPEG = ffmpeg_exe()

# ---------- モデル（import 時ではなく最初の呼び出しで読む。ハンドラは起動時に load() を呼ぶ） ----------
_M = {}


def load():
    if _M:
        return _M
    from transformers import AutoModelForImageSegmentation, pipeline as hf_pipeline
    from sam2.build_sam import build_sam2_video_predictor
    _M['birefnet'] = AutoModelForImageSegmentation.from_pretrained(
        BIREFNET_REPO, revision=BIREFNET_REV, trust_remote_code=True).to(DEV).eval().half()
    _M['sam2'] = build_sam2_video_predictor(SAM2_CFG, str(MODEL_DIR / SAM2_CKPT), device=DEV)
    _M['asr'] = hf_pipeline('automatic-speech-recognition', model=WHISPER_REPO, torch_dtype=torch.float16, device=DEV)
    return _M


# ---------- 動画の情報と読み書き ----------
def probe(path):
    """回転を反映した縦横・fps・長さ。ffprobe が無い環境(imageio-ffmpeg)でも動くよう ffmpeg の出力を読む"""
    err = subprocess.run([FFMPEG, '-hide_banner', '-i', path], capture_output=True, text=True, encoding='utf-8', errors='replace').stderr
    m = re.search(r'Duration: (\d+):(\d+):([\d.]+)', err)
    if not m:
        raise ValueError('動画として読めませんでした')
    duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    f = re.search(r'Video:.*?([\d.]+) fps', err)
    fps = float(f[1]) if f else 30.0
    png = subprocess.run([FFMPEG, '-v', 'error', '-i', path, '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'], capture_output=True).stdout
    first = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    if first is None:
        raise ValueError('映像を読めませんでした')
    h, w = first.shape[:2]
    has_audio = 'Audio:' in err
    return {'w': w, 'h': h, 'fps': min(fps, 60.0), 'duration': duration, 'audio': has_audio}


def read_frames(path, fps, w, h):
    """一定 fps に直した RGB のコマを順に返す（可変フレームレートの iPhone 動画でも音とずれないように）"""
    p = subprocess.Popen([FFMPEG, '-v', 'error', '-i', path, '-vf', f'fps={fps},scale={w}:{h}', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'],
                         stdout=subprocess.PIPE)
    size = w * h * 3
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.wait()


def encoder(src, out, w, h, fps, audio):
    cmd = [FFMPEG, '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{w}x{h}', '-r', f'{fps}', '-i', '-']
    if audio:
        cmd += ['-i', src, '-map', '0:v', '-map', '1:a:0', '-c:a', 'aac', '-b:a', '192k', '-shortest']
    cmd += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
            '-map_metadata', '-1', str(out)]  # -map_metadata -1: 位置情報などの撮影情報を一切持ち込まない
    return subprocess.Popen(cmd, stdin=subprocess.PIPE)


# ---------- 背景（アプリの PRESETS と同じ色） ----------
def _hex(c):
    return np.array([int(c[i:i + 2], 16) for i in (1, 3, 5)], np.float32)


def _vgrad(w, h, stops):
    y = np.linspace(0, 1, h, dtype=np.float32)
    ps = [p for p, _ in stops]
    col = np.stack([np.interp(y, ps, [_hex(c)[k] for _, c in stops]) for k in range(3)], -1)
    return np.repeat(col[:, None, :], w, 1)


def background(w, h, preset='夕焼け', image=None):
    if image is not None:  # 写真: 全面を覆うように拡大して中央を切り出す
        s = max(w / image.shape[1], h / image.shape[0])
        im = cv2.resize(image, (round(image.shape[1] * s), round(image.shape[0] * s)), interpolation=cv2.INTER_AREA)
        y, x = (im.shape[0] - h) // 2, (im.shape[1] - w) // 2
        return im[y:y + h, x:x + w].astype(np.uint8)
    rng = np.random.default_rng(7)
    if preset == '夜空':
        bg = _vgrad(w, h, [(0, '#060816'), (0.7, '#1c2650'), (1, '#3b3f6e')])
        for _ in range(250):
            x, y, s, a = rng.random() * w, rng.random() * h * 0.8, 1 + rng.random() * 2.5, 0.3 + rng.random() * 0.7
            x0, y0 = int(x), int(y)
            bg[y0:y0 + int(s) + 1, x0:x0 + int(s) + 1] = bg[y0:y0 + int(s) + 1, x0:x0 + int(s) + 1] * (1 - a) + 255 * a
    elif preset == '青空':
        bg = _vgrad(w, h, [(0, '#3d8fd6'), (0.6, '#8cc8f0'), (1, '#e4f3ff')])
    elif preset == 'くもり':
        bg = _vgrad(w, h, [(0, '#4b5660'), (1, '#a7b1b8')])
    elif preset == '桜':
        bg = _vgrad(w, h, [(0, '#f7c6d4'), (1, '#fff1f4')])
        for _ in range(120):
            layer = bg.copy()
            cv2.ellipse(layer, (int(rng.random() * w), int(rng.random() * h)), (int(6 + rng.random() * 10), int(4 + rng.random() * 6)),
                        rng.random() * 180, 0, 360, (240, 140, 170), -1)
            a = 0.3 + rng.random() * 0.5
            bg = bg * (1 - a) + layer * a
    else:  # 夕焼け
        bg = _vgrad(w, h, [(0, '#2b1638'), (0.45, '#b8405a'), (0.75, '#f08a5d'), (1, '#ffd38a')])
        r = min(w, h) * 0.5
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        d = np.sqrt((xx - w / 2) ** 2 + (yy - h * 0.7) ** 2) / r
        a = np.clip(1 - (d - 0.15) / 0.85, 0, 1)[..., None]  # 中心ほど明るい太陽
        sun = np.where(d[..., None] < 0.15, _hex('#fff6d0'), _hex('#ffe0a0'))
        bg = bg * (1 - a) + sun * a
    return np.clip(bg, 0, 255).astype(np.uint8)


# ---------- 歌詞 ----------
def transcribe(src, duration):
    """音声認識 → 単語ごとの [{start, end, text}]"""
    pcm = subprocess.run([FFMPEG, '-v', 'error', '-i', src, '-ac', '1', '-ar', '16000', '-f', 'f32le', '-'], capture_output=True).stdout
    audio = np.frombuffer(pcm, np.float32)
    if audio.size == 0:
        return []
    out = load()['asr']({'raw': audio, 'sampling_rate': 16000}, return_timestamps='word', chunk_length_s=30, batch_size=8,
                        generate_kwargs={'language': 'japanese', 'task': 'transcribe'})
    segs = []
    for c in out.get('chunks', []):
        s, e = c['timestamp']
        if s is None:
            continue
        segs.append({'start': float(s), 'end': float(e if e is not None else min(duration, s + 1)), 'text': c['text']})
    return segs


def font(size):
    for f in FONTS:
        if pathlib.Path(f).exists():
            return ImageFont.truetype(f, size)
    return ImageFont.load_default(size)


def lyric_layer(text, w, h):
    """歌詞1行ぶんの RGBA 画像（白文字＋影）と貼る位置。縦はSNSの操作ボタンに隠れない高さ"""
    size = round(min(w, h) * 0.065)
    f = font(size)
    tw = f.getlength(text)
    if tw > w * 0.9:
        f = font(max(12, int(size * w * 0.9 / tw)))
        tw = f.getlength(text)
    pad = f.size
    im = Image.new('RGBA', (int(tw) + pad * 2, f.size * 2 + pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((pad, pad), text, font=f, fill=(0, 0, 0, 220))
    im = im.filter(ImageFilter.GaussianBlur(f.size * 0.18))
    ImageDraw.Draw(im).text((pad, pad), text, font=f, fill=(255, 255, 255, 255))
    base = h * 0.74 if h > w else h * 0.9
    x, y = int(w / 2 - tw / 2 - pad), int(base - f.size - pad)
    return np.asarray(im), x, y


def overlay(canvas, layer):
    rgba, x, y = layer
    h, w = canvas.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(w, x + rgba.shape[1]), min(h, y + rgba.shape[0])
    if x0 >= x1 or y0 >= y1:
        return
    part = rgba[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
    a = part[..., 3:] / 255
    region = canvas[y0:y1, x0:x1].astype(np.float32)
    canvas[y0:y1, x0:x1] = (region * (1 - a) + part[..., :3] * a).astype(np.uint8)


# ---------- 人物の形 ----------
MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)


@torch.no_grad()
def birefnet(rgb):
    m = load()['birefnet']
    x = torch.from_numpy(cv2.resize(rgb, (1024, 1024))).to(DEV).permute(2, 0, 1)[None].float() / 255
    x = ((x - MEAN.to(DEV)) / STD.to(DEV)).half()
    p = m(x)[-1].sigmoid()[0, 0].float().cpu().numpy()
    return cv2.resize(p, (rgb.shape[1], rgb.shape[0]))


def sam2_chunk(frames, seed):
    """frames: 区切り内の RGB コマ / seed: 先頭コマの人物の形(bool)。各コマの人物らしさ(0..1)を返す"""
    pred = load()['sam2']
    d = pathlib.Path(tempfile.mkdtemp(prefix='sam2_'))
    try:
        for i, f in enumerate(frames):
            cv2.imwrite(str(d / f'{i:05d}.jpg'), cv2.cvtColor(f, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 95])
        out = [None] * len(frames)
        with torch.inference_mode(), torch.autocast(DEV, dtype=torch.bfloat16):
            st = pred.init_state(video_path=str(d), offload_video_to_cpu=True)
            pred.add_new_mask(st, frame_idx=0, obj_id=1, mask=seed)
            for fi, _, logits in pred.propagate_in_video(st):
                out[fi] = torch.sigmoid(logits[0, 0].float()).cpu().numpy()
            pred.reset_state(st)
        return [o if o is not None else np.zeros(frames[0].shape[:2], np.float32) for o in out]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def fill_holes(on):
    """上・左・右の端につながらない背景＝輪郭の内側の穴を黒にする（アプリの mask.js と同じ）"""
    _, lab = cv2.connectedComponents((on == 0).astype(np.uint8), connectivity=4)
    edge = np.unique(np.concatenate([lab[0], lab[:, 0], lab[:, -1]]))
    on[(on == 0) & ~np.isin(lab, edge)] = 1
    return on


# ---------- 本体 ----------
def run(src, out_dir, preset='夕焼け', bg_image=None, lyrics=(), progress=lambda stage, p: None):
    t_start = time.time()
    load()
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    fps, dur = info['fps'], info['duration']
    k = SEG_LONG / max(info['w'], info['h'])
    sw, sh = round(info['w'] * k / 2) * 2, round(info['h'] * k / 2) * 2
    total = max(1, int(dur * fps))

    progress('lyrics', 0)
    timed = []
    if lyrics:
        timed = align_lyrics(list(lyrics), transcribe(src, dur), dur)
    t_lyrics = time.time()

    bgs = {n: background(w, h, preset, bg_image) for n, (w, h) in OUTPUTS.items()}
    layers = {n: {} for n in OUTPUTS}
    encs = {n: encoder(src, out_dir / f'{n}.mp4', w, h, fps, info['audio']) for n, (w, h) in OUTPUTS.items()}

    keep = np.zeros((sh, sw), np.uint8)
    done, prev_frame, prev_mask = 0, None, None

    def emit(mask, t):
        for n, (w, h) in OUTPUTS.items():
            s = h / sh  # 人物は高さを合わせて中央に置く（背景は全面）
            dw = round(sw * s)
            a = cv2.resize(mask.astype(np.float32), (dw, h), interpolation=cv2.INTER_LINEAR)
            x0 = (w - dw) // 2
            alpha = np.zeros((h, w), np.float32)
            sx0, dx0 = max(0, -x0), max(0, x0)
            width = min(dw - sx0, w - dx0)
            alpha[:, dx0:dx0 + width] = a[:, sx0:sx0 + width]
            frame = (bgs[n] * (1 - alpha[..., None])).astype(np.uint8)  # 人物＝真っ黒
            line = next((l for l in timed if l['start'] <= t < l['end']), None)
            if line:
                if line['text'] not in layers[n]:
                    layers[n][line['text']] = lyric_layer(line['text'], w, h)
                overlay(frame, layers[n][line['text']])
            encs[n].stdin.write(frame.tobytes())

    def process(chunk, overlap):
        nonlocal keep, done, prev_mask
        b = [birefnet(f) for f in chunk]
        seed = prev_mask.astype(bool) if overlap else b[0] > 0.5
        s = sam2_chunk(chunk, seed)
        for i in range(len(chunk)):
            prob = (b[i] + s[i]) / 2
            keep = np.where(prob > 0.65, 1, np.where(prob < 0.35, 0, keep)).astype(np.uint8)  # 迷う画素は前のコマのまま
            mask = fill_holes(keep.copy())
            if overlap and i == 0:
                continue  # 前の区切りの最後のコマ（つなぎ目用）は出力済み
            emit(mask, done / fps)
            done += 1
            prev_mask = mask
        progress('video', min(1.0, done / total))

    chunk = []
    for f in read_frames(src, fps, sw, sh):
        chunk.append(f)
        if len(chunk) == CHUNK:
            process(chunk, prev_frame is not None)
            prev_frame = chunk[-1]
            chunk = [prev_frame]  # 次の区切りは1コマ重ねて始め、形を引き継いでつなぎ目の飛びを防ぐ
    if len(chunk) > (1 if prev_frame is not None else 0):
        process(chunk, prev_frame is not None)

    for e in encs.values():
        e.stdin.close()
        e.wait()
    progress('done', 1)
    return {'ok': True, 'duration': dur, 'fps': fps, 'frames': done, 'lyrics_lines': len(timed),
            'stats': {'lyrics_s': round(t_lyrics - t_start, 1), 'total_s': round(time.time() - t_start, 1),
                      'sec_per_frame': round((time.time() - t_lyrics) / max(1, done), 3)},
            'timed': timed, 'files': {n: str(out_dir / f'{n}.mp4') for n in OUTPUTS}}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--out', default='debug/worker_out')
    ap.add_argument('--bg', default='夕焼け')
    ap.add_argument('--bg-image')
    ap.add_argument('--lyrics', help='歌詞のテキストファイル（1行ずつ）')
    a = ap.parse_args()
    img = cv2.cvtColor(cv2.imread(a.bg_image), cv2.COLOR_BGR2RGB) if a.bg_image else None
    lines = [l.strip() for l in pathlib.Path(a.lyrics).read_text(encoding='utf-8').splitlines() if l.strip()] if a.lyrics else []
    res = run(a.video, a.out, a.bg, img, lines, progress=lambda s, p: print(f'{s} {p:.0%}', flush=True))
    print(json.dumps({k: v for k, v in res.items() if k != 'timed'}, ensure_ascii=False, indent=1))
    for l in res['timed']:
        print(f"{l['start']:6.1f}-{l['end']:6.1f} {l['text']}")
