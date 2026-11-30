"""「マイクを残す」の試作確認: 区切り1つ分（既定90コマ）で、マイク無し／有りのシルエットを並べた画像を作る。
使い方: tools/.venv/Scripts/python tools/props_test.py 動画.mp4 [--start 5] [--frames 90]
出力:   debug/out/props_<動画名>.jpg（各列 = 元｜マイク無し｜マイク有り、上から下へ時間）
"""
import argparse
import pathlib
import sys

import cv2
import numpy as np
import torch

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'worker'))
import pipeline  # noqa: E402
import props  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--start', type=float, default=0)
    ap.add_argument('--frames', type=int, default=90)
    a = ap.parse_args()
    info = pipeline.probe(a.video)
    k = pipeline.SEG_LONG / max(info['w'], info['h'])
    sw, sh = round(info['w'] * k / 2) * 2, round(info['h'] * k / 2) * 2
    frames, skip = [], int(a.start * info['fps'])
    for i, f in enumerate(pipeline.read_frames(a.video, info['fps'], sw, sh)):
        if i >= skip:
            frames.append(f.copy())
        if len(frames) >= a.frames:
            break

    pipeline.load()
    pred = pipeline.load()['sam2']
    x = pipeline.prep(frames)
    seed = (pipeline.birefnet(x[:1], (sh, sw))[0] > 0.5).cpu().numpy()
    boxes = props.detect(frames[0])
    print('見つけたマイク類の枠:', boxes.round().tolist())
    person, prop = [None] * len(frames), [None] * len(frames)
    with torch.inference_mode(), torch.autocast('cuda', dtype=torch.bfloat16):
        st = pred.init_state(video_path=(x, sh, sw))
        pred.add_new_mask(st, frame_idx=0, obj_id=1, mask=seed)
        for j, b in enumerate(boxes):
            pred.add_new_points_or_box(st, frame_idx=0, obj_id=2 + j, box=b)
        for fi, ids, logits in pred.propagate_in_video(st):
            p = torch.sigmoid(logits[:, 0].float()).cpu().numpy()
            ids = list(ids)
            person[fi] = p[ids.index(1)]
            others = [p[n] for n, o in enumerate(ids) if o != 1]
            prop[fi] = np.max(others, 0) if others else np.zeros_like(person[fi])
        pred.reset_state(st)

    bg = np.full((sh, sw, 3), (90, 140, 230), np.uint8)
    cols = []
    for i in range(0, len(frames), max(1, len(frames) // 6)):
        on = (person[i] > 0.5)
        withp = on | (prop[i] > 0.5)
        tiles = [frames[i][..., ::-1], np.where(on[..., None], 0, bg), np.where(withp[..., None], 0, bg)]
        cols.append(np.vstack([cv2.resize(t.astype(np.uint8), (sw // 3, sh // 3)) for t in tiles]))
    sheet = np.hstack(cols)
    out = ROOT / 'debug' / 'out' / f'props_{pathlib.Path(a.video).stem[:20]}.jpg'
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imencode('.jpg', sheet)[1].tofile(str(out))
    print(out)


if __name__ == '__main__':
    main()
