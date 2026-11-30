# シルエット仕上げ（Webアプリ）

iPhoneのSafariで開き、歌の動画を1本入れると、
人物を真っ黒なシルエットにして作り物の背景に差し替え、歌詞を自動で合わせて、
縦（TikTok・Instagram・YouTubeショート・X）と横（YouTube・X）のMP4を書き出す。

- 処理はすべて端末内（サーバー代0円・動画を外へ送らない）。部屋の映像は一切描かない。
- 歌詞の時刻: Whisper（whisper-base_timestamped, 約80MB, 初回のみ読み込み）で聞き取り → 貼った歌詞と文字で突き合わせ（align.js）。
- 位置情報: 元動画にあれば知らせる。完成動画に残っていたら書き出しを取り消す。

## ファイル
- index.html / app.js … 画面と処理
- align.js … 歌詞の行と時刻の突き合わせ（テスト: `node --test`）

## 動かす
- 手元: `python -m http.server 8765` → http://localhost:8765
- iPhoneで使うには HTTPS の公開先が必要（GitHub Pages / Cloudflare Pages など。静的ファイルを置くだけ）。

## モデル比較（パソコン用の検証道具）
同じ動画で複数の切り抜きモデルを並べ、0.1秒ごとのタイムライン画像を `debug/out/` に書き出す。
`debug/` と `tools/.venv/`・`tools/models/` は公開しない（.gitignore）。

```
py -3.12 -m venv tools/.venv
tools/.venv/Scripts/python -m pip install mediapipe opencv-python onnxruntime
# tools/models/ に置くもの: selfie.tflite / selfie_multiclass.tflite（MediaPipe公式）、rvm_mobilenetv3_fp32.onnx（RobustVideoMatting v1.0.0 リリース）
tools/.venv/Scripts/python tools/compare.py debug/動画.mp4 --start 0 --dur 10
```
