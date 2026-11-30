"""Docker のビルド時にモデルの重みをイメージへ焼き込む（実行時のダウンロードをゼロにして起動を速くする）。"""
import pathlib
import urllib.request

import pipeline

pipeline.MODEL_DIR.mkdir(parents=True, exist_ok=True)
ckpt = pipeline.MODEL_DIR / pipeline.SAM2_CKPT
if not ckpt.exists():
    urllib.request.urlretrieve(f'https://dl.fbaipublicfiles.com/segment_anything_2/092824/{pipeline.SAM2_CKPT}', ckpt)

from transformers import AutoModelForImageSegmentation, pipeline as hf_pipeline  # noqa: E402

# BiRefNet は外部のモデル定義コードを使うので、中身を確認した版に固定する（pipeline.BIREFNET_REV）
AutoModelForImageSegmentation.from_pretrained(pipeline.BIREFNET_REPO, revision=pipeline.BIREFNET_REV, trust_remote_code=True)
hf_pipeline('automatic-speech-recognition', model=pipeline.WHISPER_REPO)
# 「マイクを残す」用（worker/props.py）
from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor  # noqa: E402
import props  # noqa: E402
AutoProcessor.from_pretrained(props.DINO_REPO)
AutoModelForZeroShotObjectDetection.from_pretrained(props.DINO_REPO)
print('models ready:', sorted(p.name for p in pathlib.Path(pipeline.MODEL_DIR).iterdir()))
