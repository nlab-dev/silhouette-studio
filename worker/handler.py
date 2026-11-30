"""RunPod Serverless のハンドラ。

入力（job["input"]）:
  { "job_id": str,
    "video_url": "R2 の署名付きGET（https）",
    "outputs": { "tate": "R2 の署名付きPUT", "yoko": "R2 の署名付きPUT" },
    "background": { "preset": "夕焼け|夜空|青空|くもり|桜" } または { "image_url": "R2 の署名付きGET" },
    "lyrics": ["1行目", ...],
    "mode": "quality|standard|fast"（省略時 quality）, "keep_mic": true|false（省略時 false） }
  { "warmup": true } … モデルを読み込んで待機させるだけ

出力: { ok, duration, stats, lyrics_lines } / 失敗時 { ok: false, error }
進捗: progress_update で { stage: lyrics|video|done, progress: 0..1 }
動画と完成品はワーカー内に残さない（処理後に作業フォルダごと消す）。
"""
import os
import pathlib
import shutil
import tempfile
import urllib.request

import cv2
import runpod

import pipeline

pipeline.load()  # ワーカー起動時に読む＝ジョブごとの待ち時間を減らす

PRESETS = {'夕焼け', '夜空', '青空', 'くもり', '桜'}
MAX_BYTES = 2 * 1024 ** 3  # 動画は2GBまで
MAX_LINES = 300


def _https(url):
    if not isinstance(url, str) or not url.startswith('https://'):
        raise ValueError('URL が https ではありません')
    return url


def download(url, path, limit=MAX_BYTES):
    with urllib.request.urlopen(_https(url), timeout=120) as r, open(path, 'wb') as f:
        n = 0
        while chunk := r.read(1 << 20):
            n += len(chunk)
            if n > limit:
                raise ValueError('ファイルが大きすぎます')
            f.write(chunk)


def upload(path, url):
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        req = urllib.request.Request(_https(url), data=f, method='PUT',
                                     headers={'Content-Type': 'video/mp4', 'Content-Length': str(size)})
        with urllib.request.urlopen(req, timeout=900) as r:
            if r.status >= 300:
                raise RuntimeError(f'完成動画のアップロードに失敗しました（{r.status}）')


def handler(job):
    inp = job.get('input') or {}
    if inp.get('warmup'):
        return {'ok': True, 'warmup': True}
    work = pathlib.Path(tempfile.mkdtemp(prefix='job_'))
    try:
        src = work / 'in.mp4'
        download(inp.get('video_url'), src)
        bg = inp.get('background') or {}
        img = None
        if bg.get('image_url'):
            download(bg['image_url'], work / 'bg', 50 * 1024 ** 2)
            raw = cv2.imread(str(work / 'bg'))
            if raw is None:
                raise ValueError('背景の画像を読めませんでした')
            img = cv2.cvtColor(raw, cv2.COLOR_BGR2RGB)
        preset = bg.get('preset') if bg.get('preset') in PRESETS else '夕焼け'
        lyrics = [str(l).strip()[:100] for l in (inp.get('lyrics') or []) if str(l).strip()][:MAX_LINES]
        mode = inp.get('mode') or 'quality'
        if mode not in pipeline.MODES:
            raise ValueError(f'仕上がりの指定が違います: {mode}')
        keep_mic = inp.get('keep_mic') is True

        def progress(stage, p):
            runpod.serverless.progress_update(job, {'stage': stage, 'progress': round(p, 3)})

        res = pipeline.run(str(src), work / 'out', preset, img, lyrics, progress, mode=mode, keep_mic=keep_mic)
        outputs = inp.get('outputs') or {}
        for name, path in res['files'].items():
            if name in outputs:
                upload(path, outputs[name])
        return {'ok': True, 'duration': res['duration'], 'stats': res['stats'], 'lyrics_lines': res['lyrics_lines']}
    except Exception as e:  # 失敗は理由を返す（画面に出す）
        return {'ok': False, 'error': f'{type(e).__name__}: {e}'}
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    runpod.serverless.start({'handler': handler})
