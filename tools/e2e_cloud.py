"""本番の通し確認: アプリのAPIへ動画を上げ → クラウドGPUで処理 → 完成動画を受け取り、中身を確かめる。
iPhone で試す前に、公開したアプリが端から端まで動くかをパソコンから1回で確かめるための道具。

使い方:  tools/.venv/Scripts/python tools/e2e_cloud.py 動画.mp4 [--base https://zeni-silhouette.pages.dev] [--bg 夜空] [--lyrics 歌詞.txt]
合言葉は D:\\ai_tools\\zeni-keys\\app.env の PASSPHRASE を読む（画面には出さない）。
結果:    output/e2e_<日時>/ に tate.mp4・yoko.mp4。各段階の時間と、確かめた項目の合否を表示する。
費用:    クラウドGPUを1回使う（20秒の動画で数円〜十数円の見込み）。
"""
import argparse
import json
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
KEYS = pathlib.Path(r'D:\ai_tools\zeni-keys\app.env')
LOC_MARKS = [b'\xa9xyz', b'ISO6709']  # iPhone 動画の位置情報の印（アプリの hasLocation と同じ）


def passphrase(path):
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.startswith('PASSPHRASE='):
            v = line.split('=', 1)[1].strip().strip('"\'')
            if v:
                return v
    raise SystemExit(f'合言葉が見つかりません: {path} の PASSPHRASE=')


def call(method, url, token=None, body=None, data=None, headers=None, timeout=60):
    h = dict(headers or {})
    h.setdefault('User-Agent', 'zeni-e2e-check/1.0')  # 既定の Python-urllib は Cloudflare のボット対策に弾かれる（エラー1010）
    if token:
        h['Authorization'] = f'Bearer {token}'
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        h['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw[:1] in (b'{', b'[') else raw)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw[:300]


def ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def media_info(path):
    err = subprocess.run([ffmpeg(), '-hide_banner', '-i', str(path)], capture_output=True, text=True, encoding='utf-8', errors='replace').stderr
    d = re.search(r'Duration: (\d+):(\d+):([\d.]+)', err)
    size = re.search(r'Video:.*?(\d{3,5})x(\d{3,5})', err)
    return {'duration': int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else None,
            'video': size and (int(size[1]), int(size[2])), 'audio': 'Audio:' in err}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('video')
    ap.add_argument('--base', default='https://zeni-silhouette.pages.dev')
    ap.add_argument('--bg', default='夜空')
    ap.add_argument('--lyrics')
    ap.add_argument('--mode', default='quality', choices=['quality', 'standard', 'fast'])
    ap.add_argument('--keep-mic', action='store_true')
    ap.add_argument('--keys', default=str(KEYS))
    ap.add_argument('--timeout-min', type=float, default=60)
    a = ap.parse_args()
    token = passphrase(pathlib.Path(a.keys))
    src = pathlib.Path(a.video)
    lines = [l.strip() for l in pathlib.Path(a.lyrics).read_text(encoding='utf-8').splitlines() if l.strip()] if a.lyrics else []
    t = {'start': time.time()}
    checks = []

    st, r = call('POST', f'{a.base}/api/jobs', token)
    if st != 200:
        raise SystemExit(f'ジョブを作れませんでした: {st} {r}')
    job = r['job_id']
    print(f'ジョブ作成 OK（{job[:8]}…）')

    with open(src, 'rb') as f:  # 署名付きURLへ直接 PUT（アプリと同じ経路）
        st, _ = call('PUT', r['upload']['video'], data=f, headers={'Content-Length': str(src.stat().st_size)}, timeout=1800)
    if st >= 300:
        raise SystemExit(f'動画を上げられませんでした: {st}')
    t['uploaded'] = time.time()
    print(f'アップロード OK（{src.stat().st_size / 1e6:.1f}MB・{t["uploaded"] - t["start"]:.0f}秒）')

    st, r = call('POST', f'{a.base}/api/jobs/{job}/run', token, body={'background': {'preset': a.bg}, 'lyrics': lines, 'mode': a.mode, 'keep_mic': a.keep_mic})
    if st != 202:
        raise SystemExit(f'処理を頼めませんでした: {st} {r}')
    print('処理依頼 OK')

    last = None
    while True:
        if time.time() - t['uploaded'] > a.timeout_min * 60:
            raise SystemExit('時間切れ（処理が終わりませんでした）')
        st, r = call('GET', f'{a.base}/api/jobs/{job}', token)
        if st != 200:
            raise SystemExit(f'状態を読めませんでした: {st} {r}')
        now = (r.get('state'), r.get('stage'), round(r.get('progress') or 0, 2))
        if now != last:
            print(f'  {time.time() - t["uploaded"]:5.0f}秒  {now[0]} {now[1] or ""} {now[2]:.0%}')
            last = now
        if r['state'] == 'done':
            break
        if r['state'] == 'error':
            raise SystemExit(f'処理が失敗しました: {r.get("error")}')
        time.sleep(10)
    t['done'] = time.time()

    out = ROOT / 'output' / f'e2e_{time.strftime("%Y%m%d-%H%M%S")}'
    out.mkdir(parents=True)
    src_info = media_info(src)
    for name, want in [('tate', (1080, 1920)), ('yoko', (1920, 1080))]:
        st, data = call('GET', r['outputs'][name], timeout=600)
        if st != 200 or not isinstance(data, bytes):
            raise SystemExit(f'{name} を受け取れませんでした: {st}')
        p = out / f'{name}.mp4'
        p.write_bytes(data)
        info = media_info(p)
        checks += [
            (f'{name}: 画面の大きさ {want[0]}x{want[1]}', info['video'] == want),
            (f'{name}: 音が入っている', info['audio'] == src_info['audio']),
            (f'{name}: 長さが元と1秒以内', info['duration'] is not None and src_info['duration'] is not None
             and abs(info['duration'] - src_info['duration']) <= 1.0),
            (f'{name}: 位置情報が入っていない', not any(m in data for m in LOC_MARKS)),
        ]
    print(f'\n受け取り先: {out}')
    print(f'時間: アップロード {t["uploaded"] - t["start"]:.0f}秒 / 処理 {t["done"] - t["uploaded"]:.0f}秒（起動待ちを含む）')
    for label, ok in checks:
        print(f'  {"OK " if ok else "NG "} {label}')
    sys.exit(0 if all(ok for _, ok in checks) else 1)


if __name__ == '__main__':
    main()
