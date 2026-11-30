"""handler.py をネットに出さずに通しで確かめる（Docker の中で使う）。

ダウンロード/アップロード/進捗送信だけを手元のファイル操作に差し替え、warmup と動画1本の処理を handler() に通す。
URL は https 形式のダミー（handler の https 検査はそのまま効く）。

  docker run --rm --gpus all -v <動画のフォルダ>:/data:ro -v <このファイル>:/app/bench_handler_smoke.py:ro \
      silhouette-worker:test python -u /app/bench_handler_smoke.py /data/動画.mp4 /out
"""
import json
import pathlib
import shutil
import sys
import time

t0 = time.time()
import handler  # noqa: E402  import 時に pipeline.load()（モデル読み込み）が走る

print('import+load_s', round(time.time() - t0, 1), flush=True)
src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
FILES = {'https://example.invalid/in.mp4': src}
sent = []
handler.download = lambda url, path, limit=handler.MAX_BYTES: shutil.copy(FILES[handler._https(url)], path)
handler.upload = lambda path, url: shutil.copy(path, out / pathlib.Path(handler._https(url)).name)
handler.runpod.serverless.progress_update = lambda job, p: sent.append(p)

assert handler.handler({'id': 'w', 'input': {'warmup': True}}) == {'ok': True, 'warmup': True}
print('warmup ok', flush=True)
assert handler.handler({'id': 'h', 'input': {'video_url': 'http://example.invalid/in.mp4'}})['ok'] is False  # http は拒否

job = {'id': 'j', 'input': {'job_id': 'j', 'video_url': 'https://example.invalid/in.mp4',
                            'outputs': {'tate': 'https://example.invalid/tate.mp4', 'yoko': 'https://example.invalid/yoko.mp4'},
                            'background': {'preset': '夜空'}, 'lyrics': ['テストの歌詞です', '二行目の歌詞']}}
t = time.time()
res = handler.handler(job)
print(json.dumps(res, ensure_ascii=False), 'job_s', round(time.time() - t, 1), flush=True)
assert res['ok'], res
for n in ('tate', 'yoko'):
    assert (out / f'{n}.mp4').stat().st_size > 100_000, n
assert sent and sent[-1]['stage'] == 'done', sent[-3:]
print('progress updates', len(sent), 'stages', sorted({p['stage'] for p in sent}))
print('SMOKE OK')
