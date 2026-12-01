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
import logging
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
import torch.nn.functional as F
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import props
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
log = logging.getLogger('silhouette')


def ff(args, **kw):
    """ffmpeg を1回動かす。入力の窓口(stdin)は使わない。
    画面版（pythonw）には入力の窓口が無く、ffmpeg がそれを読もうとして失敗することがあるため"""
    return subprocess.run([FFMPEG, '-nostdin', '-hide_banner', *args], stdin=subprocess.DEVNULL, capture_output=True, **kw)


def tail(text, n=8):
    """ffmpeg などのエラー出力の最後の数行（原因はたいてい最後に出る）"""
    if isinstance(text, bytes):
        text = text.decode('utf-8', 'replace')
    return '\n'.join((text or '').strip().splitlines()[-n:])


# ---------- モデル（import 時ではなく最初の呼び出しで読む。ハンドラは起動時に load() を呼ぶ） ----------
_M = {}


def load():
    if _M:
        return _M
    from transformers import AutoModelForImageSegmentation, pipeline as hf_pipeline
    from sam2.build_sam import build_sam2_video_predictor
    import sam2.sam2_video_predictor as svp
    # SAM2 は本来 JPEG のフォルダか mp4 しか受けない。init_state に (正規化済みコマ, 高さ, 幅) を直接渡せるようにする
    # shortcut: SAM2 の固定コミット(2b90b9f)の init_state 内部に依存。SAM2 を上げるときはこの差し替えを見直す
    orig = svp.load_video_frames
    svp.load_video_frames = lambda video_path, **k: video_path if isinstance(video_path, tuple) else orig(video_path=video_path, **k)
    _M['birefnet'] = AutoModelForImageSegmentation.from_pretrained(
        BIREFNET_REPO, revision=BIREFNET_REV, trust_remote_code=True).to(DEV).eval().half()
    _M['sam2'] = build_sam2_video_predictor(SAM2_CFG, str(MODEL_DIR / SAM2_CKPT), device=DEV)
    _M['asr'] = hf_pipeline('automatic-speech-recognition', model=WHISPER_REPO, torch_dtype=torch.float16, device=DEV)
    ver = ff(['-version'], text=True, encoding='utf-8', errors='replace').stdout.splitlines()[:1]
    log.info('準備完了: torch %s / GPU %s / ffmpeg %s (%s)', torch.__version__,
             torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'なし', ver[0] if ver else '?', FFMPEG)
    return _M


# ---------- 動画の情報と読み書き ----------
def probe(path):
    """回転を反映した縦横・fps・長さ。ffprobe が無い環境(imageio-ffmpeg)でも動くよう ffmpeg の出力を読む"""
    err = ff(['-i', path], text=True, encoding='utf-8', errors='replace').stderr
    for line in err.splitlines():
        if 'Duration:' in line or 'Stream #' in line or 'rotate' in line or 'displaymatrix' in line.lower():
            log.info('動画の情報: %s', line.strip())
    m = re.search(r'Duration: (\d+):(\d+):([\d.]+)', err)
    if not m:
        raise ValueError(f'動画として読めませんでした。ffmpeg の出力:\n{tail(err)}')
    duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    f = re.search(r'Video:.*?([\d.]+) fps', err)
    fps = float(f[1]) if f else 30.0
    r = ff(['-v', 'error', '-i', path, '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'])
    if not r.stdout:  # 空のまま画像として読むと OpenCV の分かりにくいエラーになるので、ここで理由を出す
        raise RuntimeError(f'動画の最初のコマを取り出せませんでした（ffmpeg 終了コード {r.returncode}）。ffmpeg の出力:\n{tail(r.stderr)}')
    first = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
    if first is None:
        raise ValueError('映像を読めませんでした（最初のコマが画像として壊れています）')
    h, w = first.shape[:2]
    has_audio = 'Audio:' in err
    return {'w': w, 'h': h, 'fps': min(fps, 60.0), 'duration': duration, 'audio': has_audio}


def read_frames(path, fps, w, h):
    """一定 fps に直した RGB のコマを順に返す（可変フレームレートの iPhone 動画でも音とずれないように）"""
    errf = tempfile.TemporaryFile()  # エラー出力はファイルへ（パイプだと溜まって止まることがある）
    p = subprocess.Popen([FFMPEG, '-nostdin', '-v', 'error', '-i', path, '-vf', f'fps={fps},scale={w}:{h}', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf)
    size, n = w * h * 3, 0
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            n += 1
            yield np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.wait()
        errf.seek(0)
        msg = tail(errf.read())
        errf.close()
        if msg:
            log.warning('映像の読み込みで ffmpeg が報告: %s', msg)
    if n == 0:
        raise RuntimeError(f'映像のコマを1枚も読めませんでした（ffmpeg 終了コード {p.returncode}）。\n{msg}')


def encoder(src, out, w, h, fps, audio):
    cmd = [FFMPEG, '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{w}x{h}', '-r', f'{fps}', '-i', '-']
    if audio:
        cmd += ['-i', src, '-map', '0:v', '-map', '1:a:0', '-c:a', 'aac', '-b:a', '192k', '-shortest']
    cmd += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
            '-map_metadata', '-1', str(out)]  # -map_metadata -1: 位置情報などの撮影情報を一切持ち込まない
    errf = tempfile.TemporaryFile()
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errf)
    p.errf = errf  # ファイルを渡すと p.stderr は None になるので、自分で持っておく
    log.info('書き出し開始: %s (%dx%d, %.2ffps, 音=%s)', pathlib.Path(out).name, w, h, fps, audio)
    return p


def finish(enc, name):
    """書き出しを閉じて、失敗していたら ffmpeg の理由つきで止める"""
    enc.stdin.close()
    enc.wait()
    enc.errf.seek(0)
    msg = tail(enc.errf.read())
    enc.errf.close()
    if enc.returncode != 0:
        raise RuntimeError(f'{name} の書き出しに失敗しました（ffmpeg 終了コード {enc.returncode}）。\n{msg}')
    log.info('書き出し完了: %s', name)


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
    r = ff(['-v', 'error', '-i', src, '-ac', '1', '-ar', '16000', '-f', 'f32le', '-'])
    if r.returncode != 0:
        log.warning('音声の取り出しで ffmpeg が報告: %s', tail(r.stderr))
    pcm = r.stdout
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
BATCH = 4  # BiRefNet を何コマまとめて回すか（RTX4090 で 1→4 で約1割速い。8 は速くならずメモリだけ増える）
# 速さの切り替え。birefnet_step / sam2_step: 何コマおきにそのモデルで計算するか（間のコマは前後から直線で補う。0=使わない）
# res: BiRefNet に渡す画像の一辺（SAM2 は 1024 固定なので、SAM2 を使うときは 1024 のまま）
# seg: 人物の形を計算する長辺(px)。edge: 元のコマの明暗に輪郭を吸い付ける（下の refine）
# max_fps: AI で計算するのは1秒にこのコマ数まで（60fps の動画は1コマおき。4分・60fps を毎コマだと約46分でクラウドの40分の上限を超える）。
#   輪郭の吸い付けと全画素の判定は毎コマ行う
MODES = {
    'max': {'birefnet_step': 1, 'sam2_step': 1, 'res': 1024, 'seg': 1920, 'edge': True, 'max_fps': 30},
    'quality': {'birefnet_step': 1, 'sam2_step': 1, 'res': 1024},
}
# 画面の名前: quality＝「標準」/ max＝「最上級」（2026-12-01 に一段ずつ上げた。以前の standard・fast は廃止）
# max の実測（RTX4090）: 30fps のダンス 0.19秒/コマ（quality 0.14）/ 60fps の歌 0.13秒/コマ（1コマおき計算のため）
# 以前の実測（RTX4090、20秒の歌・33秒のダンス、quality との形の差＝変化した画素の平均。standard/fast は今は無い）:
#   quality 0.13-0.14秒/コマ / 旧standard 0.08秒・歌 0.10%・ダンス 0.89% / fast 0.06-0.08秒・歌 0.15%・ダンス 1.21%
#   間引くと、速い動きのコマで手足が1コマ前の位置に残る（歌の動画ではほぼ出ない）。
#   SAM2 を外すと背景の横長の物を人物と取り違える（歌 0.8%）ので使わない。
#   BiRefNet だけ間引く（birefnet_step 2, sam2_step 1）は差が小さい（歌 0.05%・ダンス 0.23%）が 1割強しか速くならない。


@torch.no_grad()
def prep(frames, res=1024):
    """区切りの RGB コマ → 1024x1024 に伸ばして正規化した GPU 上の (N,3,1024,1024)。BiRefNet と SAM2 の共通の入力
    （以前は SAM2 用に JPEG を書いて読み直していた。その分の時間と画質の劣化をなくす）"""
    x = torch.empty((len(frames), 3, res, res), device=DEV)
    mean, std = MEAN.to(DEV), STD.to(DEV)
    for i in range(0, len(frames), 16):
        f = torch.from_numpy(np.stack(frames[i:i + 16])).to(DEV).permute(0, 3, 1, 2).float()
        x[i:i + 16] = (F.interpolate(f, size=(res, res), mode='bilinear', align_corners=False).round() / 255 - mean) / std  # 以前と同じく 0..255 の整数段に丸める（境目の揺れを減らす）
    return x


@torch.no_grad()
def birefnet(x, size, on=lambda f: None):
    """x: prep() の出力 / size: (高さ, 幅) / on: 進み具合(0..1)を受け取る。各コマの人物らしさ(0..1)を GPU 上の (N,高さ,幅) で返す"""
    m = load()['birefnet']
    out = []
    for i in range(0, len(x), BATCH):
        out.append(F.interpolate(m(x[i:i + BATCH].half())[-1].sigmoid().float(), size=size, mode='bilinear', align_corners=False)[:, 0])
        on(min(1.0, (i + BATCH) / len(x)))
    return torch.cat(out)


def sam2_chunk(x, seed, size, on=lambda f: None, boxes=(), masks=()):
    """x: prep() の出力 / seed: 先頭コマの人物の形(bool, numpy) / on: 進み具合(0..1)
    masks: 前の区切りの最後のコマでのマイク類の形（bool, numpy）。区切りをまたいでも同じ物を追いかけ続ける
    boxes: 先頭コマで新しく見つけたマイク類の枠（props.new_boxes の結果）。人とは別の物として一緒に追いかける。
    戻り値: (人物らしさ, マイク類らしさ or None, 最後のコマでのマイク類1つずつの形[bool numpy])。らしさは GPU 上の (N,高さ,幅)、0..1"""
    pred = load()['sam2']
    out, props_out, last = [None] * len(x), [None] * len(x), []
    n_props = len(masks) + len(boxes)
    with torch.inference_mode(), torch.autocast(DEV, dtype=torch.bfloat16):
        st = pred.init_state(video_path=(x, *size))  # load() で差し替えた読み込み口に、コマをそのまま渡す
        pred.add_new_mask(st, frame_idx=0, obj_id=1, mask=seed)
        for j, m in enumerate(masks):
            pred.add_new_mask(st, frame_idx=0, obj_id=2 + j, mask=m)
        for j, b in enumerate(boxes):
            pred.add_new_points_or_box(st, frame_idx=0, obj_id=2 + len(masks) + j, box=b)
        for fi, ids, logits in pred.propagate_in_video(st):
            p = torch.sigmoid(logits[:, 0].float())
            ids = list(ids)
            out[fi] = p[ids.index(1)]
            if len(ids) > 1:
                pp = p[[n for n, o in enumerate(ids) if o != 1]]
                pp = pp * ((pp > 0.5).float().mean((1, 2)) <= props.MAX_AREA)[:, None, None]  # 画面の大半に広がった物は捨てる
                props_out[fi] = pp.amax(0)
                if fi == len(x) - 1:
                    last = list((pp > 0.5).cpu().numpy())
            on(sum(o is not None for o in out) / len(x))
        pred.reset_state(st)
    zero = torch.zeros(size, device=DEV)
    person = torch.stack([o if o is not None else zero for o in out])
    return person, (torch.stack([o if o is not None else zero for o in props_out]) if n_props else None), last


def between(p, idx, n):
    """idx 番目のコマだけで計算した人物らしさ p から、0..n-1 の全コマ分を前後の直線補間で作る"""
    if len(idx) == 1:
        return p
    t = torch.arange(n, device=p.device, dtype=torch.float32)
    it = torch.tensor(idx, device=p.device, dtype=torch.float32)
    k = (torch.searchsorted(it, t, right=True) - 1).clamp(0, len(idx) - 2)
    w = ((t - it[k]) / (it[k + 1] - it[k]))[:, None, None]
    return p[k] * (1 - w) + p[k + 1] * w


@torch.no_grad()
def refine(m, rgb, r=6, eps=1e-4, sharp=4):
    """輪郭を元のコマの明暗の境目に吸い付ける（ガイデッドフィルタ）→ 再びくっきりさせ、境目だけ1〜2画素なめらかにする。
    m: GPU 上の (1,1,H,W) 0/1 / rgb: 同じ大きさの HxWx3 uint8。白い壁に白い服のような明暗差の無い所は元の輪郭のまま
    （吸い付けただけだとそこがぼやけるので、sharp 倍して 0..1 に切り戻す。静止画の比較で決めた）"""
    I = torch.from_numpy(rgb).to(DEV).float().mean(-1)[None, None] / 255
    box = lambda a: F.avg_pool2d(a, 2 * r + 1, stride=1, padding=r, count_include_pad=False)
    mI, mp = box(I), box(m)
    a = (box(I * m) - mI * mp) / (box(I * I) - mI * mI + eps)
    b = mp - a * mI
    return ((box(a) * I + box(b) - 0.5) * sharp + 0.5).clamp(0, 1)


def fill_holes(on):
    """上・左・右の端につながらない背景＝輪郭の内側の穴を黒にする（アプリの mask.js と同じ）"""
    _, lab = cv2.connectedComponents((on == 0).astype(np.uint8), connectivity=4)
    edge = np.unique(np.concatenate([lab[0], lab[:, 0], lab[:, -1]]))
    on[(on == 0) & ~np.isin(lab, edge)] = 1
    return on


# ---------- 本体 ----------
def run(src, out_dir, preset='夕焼け', bg_image=None, lyrics=(), progress=lambda stage, p: None, mode='quality', keep_mic=False):
    """mode: 'quality'（標準・既定）/ 'max'（最上級）。中身は MODES
    keep_mic: マイク・スタンド・ポップガードも人と一緒に黒く残す（worker/props.py）"""
    cfg = MODES[mode]
    assert cfg['res'] == 1024 or not cfg['sam2_step'], 'SAM2 は 1024 の入力しか受けない'
    t_start = time.time()
    load()
    if keep_mic:
        props.load(DEV)
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    fps, dur = info['fps'], info['duration']
    k = cfg.get('seg', SEG_LONG) / max(info['w'], info['h'])
    sw, sh = round(info['w'] * k / 2) * 2, round(info['h'] * k / 2) * 2
    total = max(1, int(dur * fps))

    log.info('設定: 仕上がり=%s / マイクを残す=%s', mode, keep_mic)
    log.info('入力: %s (%dx%d, %.2ffps, %.1f秒, 音=%s) → 計算用 %dx%d / 背景=%s / 歌詞%d行',
             pathlib.Path(src).name, info['w'], info['h'], fps, dur, info['audio'], sw, sh,
             '画像' if bg_image is not None else preset, len(lyrics))
    progress('lyrics', 0)
    timed = []
    if lyrics:
        segs = transcribe(src, dur)
        timed = align_lyrics(list(lyrics), segs, dur)
        log.info('歌詞: 音声認識 %d区間 → %d行の時刻を決定', len(segs), len(timed))
        for l in timed:
            log.info('  %6.1f〜%6.1f秒 %s', l['start'], l['end'], l['text'])
    t_lyrics = time.time()
    progress('video', 0)
    sent = [time.time()]

    def report(p):  # 区切りの途中でも進み具合を送る（送りすぎないよう1秒に1回まで）
        if time.time() - sent[0] >= 1:
            sent[0] = time.time()
            progress('video', min(1.0, p))

    bgs = {n: torch.from_numpy(background(w, h, preset, bg_image)).to(DEV).float() for n, (w, h) in OUTPUTS.items()}
    layers = {n: {} for n in OUTPUTS}
    encs = {n: encoder(src, out_dir / f'{n}.mp4', w, h, fps, info['audio']) for n, (w, h) in OUTPUTS.items()}

    keep = np.zeros((sh, sw), np.uint8)
    done, prev_frame, prev_mask, prev_props = 0, None, None, []

    @torch.no_grad()
    def emit(mask, t, rgb=None):  # 合成は GPU（CPU の numpy だと縦横2本で1コマ約70ms かかっていた）
        m = torch.from_numpy(mask).to(DEV)[None, None].float()
        if rgb is not None:
            m = refine(m, rgb)
        for n, (w, h) in OUTPUTS.items():
            s = h / sh  # 人物は高さを合わせて中央に置く（背景は全面）
            dw = round(sw * s)
            a = F.interpolate(m, size=(h, dw), mode='bilinear', align_corners=False)[0, 0]
            x0 = (w - dw) // 2
            alpha = torch.zeros((h, w), device=DEV)
            sx0, dx0 = max(0, -x0), max(0, x0)
            width = min(dw - sx0, w - dx0)
            alpha[:, dx0:dx0 + width] = a[:, sx0:sx0 + width]
            frame = (bgs[n] * (1 - alpha[..., None])).to(torch.uint8).cpu().numpy()  # 人物＝真っ黒
            line = next((l for l in timed if l['start'] <= t < l['end']), None)
            if line:
                if line['text'] not in layers[n]:
                    layers[n][line['text']] = lyric_layer(line['text'], w, h)
                overlay(frame, layers[n][line['text']])
            try:
                encs[n].stdin.write(frame.tobytes())
            except OSError:  # 書き出し側の ffmpeg が先に落ちた: その理由を出して止める
                finish(encs[n], f'{n}.mp4')
                raise

    bstep, sstep = cfg['birefnet_step'], cfg['sam2_step']
    if cfg.get('max_fps') and fps > cfg['max_fps'] * 1.1:
        bstep = sstep = max(bstep, round(fps / cfg['max_fps']))
    # 区切りの中の時間配分の目安（RTX4090 実測 ms/コマ: BiRefNet 64 / SAM2 47 / 合成と書き出し 25）。進み具合の表示だけに使う
    cost = [64 / bstep, 47 / sstep if sstep else 0, 25]
    cost = [c / sum(cost) for c in cost]

    def pick(n, step):  # 計算するコマ。区切りの最後は必ず入れる（次の区切りの種になる）
        idx = list(range(0, n, step))
        return idx if idx[-1] == n - 1 else idx + [n - 1]

    def process(chunk, overlap):
        nonlocal keep, done, prev_mask, prev_props
        n = len(chunk)
        start, new = done, n - 1 if overlap else n
        at = lambda phase, f: report((start + new * (sum(cost[:phase]) + cost[phase] * f)) / total)
        bi, si = pick(n, bstep), (pick(n, sstep) if sstep else [])
        need = sorted(set(bi) | set(si))
        pos = {f: k for k, f in enumerate(need)}
        x = prep([chunk[i] for i in need], cfg['res'])
        sub = lambda idx: x if len(idx) == len(need) else x[[pos[i] for i in idx]]
        prob = between(birefnet(sub(bi), (sh, sw), lambda f: at(0, f)), bi, n)
        pmask = None
        if sstep:
            seed = prev_mask.astype(bool) if overlap else (prob[0] > 0.5).cpu().numpy()
            carry = [m for m in prev_props if m.sum() >= 50] if overlap else []  # 消えかけた物・捨てた物（面積0）は引き継がない
            boxes = props.new_boxes(props.detect(chunk[0], person=seed), carry) if keep_mic else ()
            if keep_mic:
                log.info('マイク類: %dコマ目で 引き継ぎ%d個(面積%s)＋新しく%d個 %s', start, len(carry),
                         [f'{m.mean():.1%}' for m in carry], len(boxes), np.round(boxes).astype(int).tolist())
            person, prop, prev_props = sam2_chunk(sub(si), seed, (sh, sw), lambda f: at(1, f), boxes, carry)
            prob = (prob + between(person, si, n)) / 2
            if prop is not None:  # マイク類は人の形を整えた後に重ねる（穴埋めに混ぜると、手がマイクに触れた時に間の背景まで黒くなる）
                pmask = (between(prop, si, n) > 0.5).to(torch.uint8).cpu().numpy()  # shortcut: 揺れ止めなしの単純な二値化。ちらつくなら人と同じ揺れ止めに
        del x
        # 1=人物 / 0=背景 / 2=迷う（前のコマのまま）。GPU で判定して区切りごとにまとめて受け取る
        state = torch.where(prob > 0.65, 1, torch.where(prob < 0.35, 0, 2)).to(torch.uint8).cpu().numpy()
        del prob
        for i in range(n):
            keep = np.where(state[i] == 2, keep, state[i])
            if overlap and i == 0:
                continue  # 前の区切りの最後のコマ（つなぎ目用）は出力済み
            mask = fill_holes(keep.copy())
            prev_mask = mask  # 次の区切りの人物の種（マイク類は含めない）
            if pmask is not None:
                mask = mask | pmask[i]
            emit(mask, done / fps, chunk[i] if cfg.get('edge') else None)
            done += 1
            at(2, (i + 1) / n)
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

    for n, e in encs.items():
        finish(e, f'{n}.mp4')
    log.info('完了: %dコマ / %.1f秒（1コマ %.3f秒）', done, time.time() - t_start, (time.time() - t_lyrics) / max(1, done))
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
    ap.add_argument('--mode', default='quality', choices=list(MODES))
    ap.add_argument('--keep-mic', action='store_true', help='マイク類も黒く残す')
    a = ap.parse_args()
    img = cv2.cvtColor(cv2.imread(a.bg_image), cv2.COLOR_BGR2RGB) if a.bg_image else None
    lines = [l.strip() for l in pathlib.Path(a.lyrics).read_text(encoding='utf-8').splitlines() if l.strip()] if a.lyrics else []
    res = run(a.video, a.out, a.bg, img, lines, progress=lambda s, p: print(f'{s} {p:.0%}', flush=True), mode=a.mode, keep_mic=a.keep_mic)
    print(json.dumps({k: v for k, v in res.items() if k != 'timed'}, ensure_ascii=False, indent=1))
    for l in res['timed']:
        print(f"{l['start']:6.1f}-{l['end']:6.1f} {l['text']}")
