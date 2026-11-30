"""マイク・マイクスタンド・ポップガードを見つける（「マイクを残す」設定用）。

GroundingDINO（文字で指定した物を画像から探すAI。AR-View でも使用）で、区切りの先頭のコマから
マイク類の枠を探す。見つけた枠は pipeline 側で SAM2 に「人とは別の物」として渡し、動画の中で追いかけて、
人と一緒に黒く塗る。人の形（BiRefNet）には混ぜないので、マイクを残さない設定のときの見た目は変わらない。
"""
import numpy as np
import torch
from PIL import Image

DINO_REPO = 'IDEA-Research/grounding-dino-base'
PROMPT = 'a microphone. a microphone stand. a round mesh screen.'  # ポップガードは「a pop filter」より「丸い網の板」の方がよく見つかる（試験で 0.72）
BOX_TH, TEXT_TH = 0.22, 0.20  # ZENIさんの動画でマイク本体が 0.23〜0.34 と揺れ、0.30 だと最初の8秒を見落とした
ANCHOR_TH = 0.40  # 弱い枠は、この点数以上の枠（ポップガード 0.44〜0.77 など）につながる物だけ残す。ダンス動画の柵は最高 0.34
MAX_BOX = 0.35  # これより大きい枠は見間違い（実例: マイク一式を囲む枠 27% は正しい / 画面上半分 50% は誤り）
MAX_AREA = 0.30  # 追いかけた形がこれより広がった物は捨てる（背景ごと塗りつぶす事故を防ぐ）
_M = {}


def load(dev='cuda'):
    if not _M:
        from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor
        _M['proc'] = AutoProcessor.from_pretrained(DINO_REPO)
        _M['model'] = AutoModelForZeroShotObjectDetection.from_pretrained(DINO_REPO).to(dev).eval()
        _M['dev'] = dev
    return _M


def near_person(box, person, margin=0.25):
    """枠が人の近く（人を囲む枠を上下左右に margin 割だけ広げた範囲）に掛かっているか。
    マイクは人のすぐそばにある。離れた柱や椅子の見間違いを捨てるため"""
    ys, xs = np.nonzero(person)
    if len(xs) == 0:
        return False
    px0, px1, py0, py1 = xs.min(), xs.max(), ys.min(), ys.max()
    mx, my = (px1 - px0) * margin, (py1 - py0) * margin
    x0, y0, x1, y1 = box
    return x1 >= px0 - mx and x0 <= px1 + mx and y1 >= py0 - my and y0 <= py1 + my


def box_of(mask):
    ys, xs = np.nonzero(mask)
    return (xs.min(), ys.min(), xs.max(), ys.max()) if len(xs) else None


def iou(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def linked(boxes, scores, anchor=ANCHOR_TH, gap=0.03, size=(1, 1)):
    """強い枠（anchor 以上）から、触れている（隙間が画面の gap 割以内）枠を順にたどって残す。強い枠が無ければ何も残さない。
    マイク一式はつながって立っている。点数だけでは柵や柱（0.29〜0.34）とマイク本体（0.23〜0.34）を分けられないため"""
    gx, gy = gap * size[1], gap * size[0]
    touch = lambda a, b: a[0] - gx <= b[2] and b[0] - gx <= a[2] and a[1] - gy <= b[3] and b[1] - gy <= a[3]
    keep = [s >= anchor for s in scores]
    grew = True
    while grew:
        grew = False
        for i, b in enumerate(boxes):
            if not keep[i] and any(keep[j] and touch(b, boxes[j]) for j in range(len(boxes))):
                keep[i] = grew = True
    return [b for b, k in zip(boxes, keep) if k]


def new_boxes(boxes, masks, th=0.5, limit=6):
    """前の区切りから引き継いだマイク類の形 masks と重なる枠を除き、まだ追いかけていない物の枠だけ返す。
    引き継ぎ＋新しい枠で、追いかける物が limit 個を超えないようにする（区切りごとに物が増え続けないため）"""
    have = [b for b in map(box_of, masks) if b is not None]
    out = [b for b in boxes if all(iou(b, h) < th for h in have)]
    return np.array(out[:max(0, limit - len(masks))], np.float32).reshape(-1, 4)


@torch.no_grad()
def detect(rgb, person=None, max_boxes=4):
    """rgb: HxWx3 uint8 / person: 同じ大きさの人の形(bool)。渡すと人の近くの枠だけ残す。
    戻り値: [(x0, y0, x1, y1), ...]（画素単位・信頼度の高い順）。

    大きすぎる枠（画面の MAX_BOX 以上）は、マイクの見間違いとして捨てる。
    """
    m = load()
    h, w = rgb.shape[:2]
    inputs = m['proc'](images=Image.fromarray(rgb), text=PROMPT, return_tensors='pt').to(m['dev'])
    out = m['model'](**inputs)
    r = m['proc'].post_process_grounded_object_detection(
        out, inputs['input_ids'], threshold=BOX_TH, text_threshold=TEXT_TH, target_sizes=[(h, w)])[0]
    boxes, scores = [], []
    for box, score in sorted(zip(r['boxes'].tolist(), r['scores'].tolist()), key=lambda x: -x[1]):
        x0, y0, x1, y1 = box
        if (x1 - x0) * (y1 - y0) > MAX_BOX * w * h:
            continue
        if person is not None and not near_person(box, person):
            continue
        if any(iou(box, b) > 0.5 for b in boxes):  # 同じ物の枠の重複（スタンドが2枠など）で、本体が上限からあふれないように
            continue
        boxes.append((max(0, x0), max(0, y0), min(w - 1, x1), min(h - 1, y1)))
        scores.append(score)
    return np.array(linked(boxes, scores, size=(h, w))[:max_boxes], np.float32).reshape(-1, 4)
