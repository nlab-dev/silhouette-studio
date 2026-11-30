# シルエット仕上げ（Webアプリ）

iPhoneのSafariで開き、歌の動画を1本入れると、
人物を真っ黒なシルエットにして作り物の背景に差し替え、歌詞を自動で合わせて、
縦（TikTok・Instagram・YouTubeショート・X）と横（YouTube・X）のMP4を書き出す。

- 処理はクラウドGPU（RunPod Serverless・`worker/`）。画面は「送る → 待つ → 受け取る」だけ。部屋の映像は一切描かない。
- 動画は Cloudflare R2 に直接送り、R2 はバケット全体を「3日で自動削除」にする。完成したら元動画はすぐ消す。
- 位置情報: 元動画にあれば知らせる。完成動画に残っていたら受け取りを取り消す。
- 合言葉で守り、ジョブは24時間に10回まで（`MAX_PER_DAY`）。

## ファイル
- index.html / app.js … 画面（アップロード・待機・保存）
- functions/api/[[path]].js … 受け渡しAPI（Cloudflare Pages Functions）。設定する環境変数は先頭のコメント
  - `POST /api/jobs` → `job_id` とR2への署名付きPUT（動画・背景写真）
  - `POST /api/jobs/{id}/run` → 背景・歌詞を受けて RunPod `/run`
  - `GET /api/jobs/{id}` → 進み具合。完了なら完成動画の署名付きGET
- dev/mock-server.mjs … 手元確認用。R2とRunPodを偽物にして、画面とAPIを1つのポートで出す
- align.js / mask.js … 端末内処理の頃の部品（画面からはもう使っていない）

## 動かす
- テスト: `node --test`（APIは R2・RunPod を偽物にして確認。署名は AWS 公式の例と一致することを確認）
- 手元: `node dev/mock-server.mjs` → http://localhost:8788 （合言葉 `test`。外部には一切つながない）
- 公開: 画面とAPIを同じ Cloudflare Pages プロジェクトに置く（APIは同じ場所の `/api/` を呼ぶ）。

### 外部の用意（Cloudflare アカウント② `e69c8692…` のみ。他のアカウントには触れない）
作業用の鍵は `D:\ai_tools\zeni-keys\cloudflare.env`（gitの外。R2編集＋Pages編集・アカウント②限定・2026-12-30まで）。

済み（2026-11-30）:
- R2 バケット `zeni-media`（APAC）
  - ライフサイクル: 全オブジェクトを3日（259200秒）で削除、途中のマルチパートは1日で破棄
  - CORS: `https://zeni-silhouette.pages.dev` から `GET`/`PUT`、ヘッダー `content-type`（他の送り元は403を確認）
- Pages プロジェクト `zeni-silhouette`（本番ブランチ `main`）。**まだ何も置いていない**

未（処理の動かし方が決まってから）:
- R2 の APIトークン（`zeni-media` だけの読み書き）→ `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY`
- Pages の環境変数 `PASSPHRASE` `RUNPOD_API_KEY` `RUNPOD_ENDPOINT_ID` `R2_ACCOUNT_ID` `R2_BUCKET`(=zeni-media) `R2_ACCESS_KEY_ID` `R2_SECRET_ACCESS_KEY`、R2バインディング `BUCKET`(=zeni-media)
- RunPod: `worker/` のエンドポイント（キュー版）
- 画面とAPIの公開（今の GitHub Pages から `zeni-silhouette.pages.dev` へ移る）

## モデル比較（パソコン用の検証道具）
同じ動画で複数の切り抜きモデルを並べ、0.1秒ごとのタイムライン画像を `debug/out/` に書き出す。
`debug/` と `tools/.venv/`・`tools/models/` は公開しない（.gitignore）。

```
py -3.12 -m venv tools/.venv
tools/.venv/Scripts/python -m pip install mediapipe opencv-python onnxruntime
# tools/models/ に置くもの: selfie.tflite / selfie_multiclass.tflite（MediaPipe公式）、rvm_mobilenetv3_fp32.onnx（RobustVideoMatting v1.0.0 リリース）
tools/.venv/Scripts/python tools/compare.py debug/動画.mp4 --start 0 --dur 10
```
