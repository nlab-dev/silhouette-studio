"""マイク・マイクスタンド・ポップガードを見つける（「マイクを残す」設定用）。

GroundingDINO（文字で指定した物を画像から探すAI。AR-View でも使用）で、区切りの先頭のコマから
マイク類の枠を探す。見つけた枠は pipeline 側で SAM2 に「人とは別の物」として渡し、動画の中で追いかけて、
人と一緒に黒く塗る。人の形（BiRefNet）には混ぜないので、マイクを残さない設定のときの見た目は変わらない。
"""
import numpy as np
import torch
from PIL import Image

DINO_REPO = 'IDEA-Research/grounding-dino-base'
PROMPT = 'a microphone. a microphone stand. a pop filter.'
BOX_TH, TEXT_TH = 0.30, 0.25
_M = {}


def load(dev='cuda'):
    if not _M:
        from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor
        _M['proc'] = AutoProcessor.from_pretrained(DINO_REPO)
        _M['model'] = AutoModelForZeroShotObjectDetection.from_pretrained(DINO_REPO).to(dev).eval()
        _M['dev'] = dev
    return _M


@torch.no_grad()
def detect(rgb, max_boxes=4):
    """rgb: HxWx3 uint8。戻り値: [(x0, y0, x1, y1), ...]（画素単位・信頼度の高い順）。

    人の体を丸ごと囲む大きすぎる枠（画面の半分以上）は、マイクの見間違いとして捨てる。
    """
    m = load()
    h, w = rgb.shape[:2]
    inputs = m['proc'](images=Image.fromarray(rgb), text=PROMPT, return_tensors='pt').to(m['dev'])
    out = m['model'](**inputs)
    r = m['proc'].post_process_grounded_object_detection(
        out, inputs['input_ids'], threshold=BOX_TH, text_threshold=TEXT_TH, target_sizes=[(h, w)])[0]
    boxes = []
    for box, score in sorted(zip(r['boxes'].tolist(), r['scores'].tolist()), key=lambda x: -x[1]):
        x0, y0, x1, y1 = box
        if (x1 - x0) * (y1 - y0) > 0.5 * w * h:
            continue
        boxes.append((max(0, x0), max(0, y0), min(w - 1, x1), min(h - 1, y1)))
        if len(boxes) >= max_boxes:
            break
    return np.array(boxes, np.float32).reshape(-1, 4)
