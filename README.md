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
  - `POST /api/jobs/{id}/run` → 背景・歌詞・`keep_mic`（マイクを残す。既定 false）・`mode`（`quality`/`standard`/`fast`。既定 quality）を受けて RunPod `/run`。知らない値は400
  - `GET /api/jobs/{id}` → 進み具合。完了なら完成動画の署名付きGET
- dev/mock-server.mjs … 手元確認用。R2とRunPodを偽物にして、画面とAPIを1つのポートで出す
- align.js / mask.js … 端末内処理の頃の部品（画面からはもう使っていない）

## 動かす
- テスト: `node --test`（APIは R2・RunPod を偽物にして確認。署名は AWS 公式の例と一致することを確認）
- 手元: `node dev/mock-server.mjs` → http://localhost:8788 （合言葉 `test`。外部には一切つながない）
  - 番号を変えるときは環境変数 `PORT`。模擬RunPodは受け取った `mode`・`keep_mic` をログに出し、`mode` が速いほど早く終わる
- 公開: 画面とAPIを同じ Cloudflare Pages プロジェクトに置く（APIは同じ場所の `/api/` を呼ぶ）。

### 外部の用意（Cloudflare アカウント② `e69c8692…` のみ。他のアカウントには触れない）
作業用の鍵は `D:\ai_tools\zeni-keys\cloudflare.env`（gitの外。R2編集＋Pages編集・アカウント②限定・2026-12-30まで）。

済み（2026-11-30）:
- R2 バケット `zeni-media`（APAC）
  - ライフサイクル: 全オブジェクトを3日（259200秒）で削除、途中のマルチパートは1日で破棄
  - CORS: `https://zeni-silhouette.pages.dev` から `GET`/`PUT`、ヘッダー `content-type`（他の送り元は403を確認）
- Pages プロジェクト `zeni-silhouette`（本番ブランチ `main`）。**まだ何も置いていない**
  - 設定済み: R2バインディング `BUCKET`=`zeni-media`、`R2_ACCOUNT_ID`、`R2_BUCKET`=`zeni-media`、`MAX_PER_DAY`=10、互換日付 2026-11-30
  - 秘密（`node dev/set-secrets.mjs` で投入。値は表示しない・何度流してもよい。無い値は送らないので既存の秘密は残る）: `PASSPHRASE` `RUNPOD_API_KEY` `R2_ACCESS_KEY_ID` `R2_SECRET_ACCESS_KEY` は投入済み（R2の鍵で zeni-media への PUT/GET/DELETE を確認）

鍵ファイル（すべて `D:\ai_tools\zeni-keys\`。gitの外）:
| ファイル | 中身 | 使い道 |
|---|---|---|
| `cloudflare.env` | `CLOUDFLARE_API_TOKEN` | 設定・公開の作業用 |
| `app.env` | `PASSPHRASE`（24文字・英数字） | アプリの合言葉。歌い手さんへはここから伝える |
| `r2.env` | `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` | 署名付きURL用（R2 `zeni-media` だけの読み書き・無期限）。**Pages に投入済みのため手元のファイルは削除済み**。作り直すときは R2 の API トークンを再発行してここへ置き、set-secrets を流す |
| `runpod.env` | `RUNPOD_ENDPOINT_ID` | RunPod の窓口 `zeni-silhouette` のID（2026-11-30 作成・Pages に投入済み） |
`RUNPOD_API_KEY` は AR-View の `.env.runpod` から読む（共用・承認済み）。同じファイルの `RUNPOD_ENDPOINT_ID` は AR-View 用なので使わない。

RunPod の窓口 `zeni-silhouette`（2026-11-30 作成。手順は docs/runpod-setup.md）:
- RTX 4090・最大1台・常時0台・待機10秒・上限2400秒・FlashBoot オン・作業容量50GB・CUDA 12.4以上
- FlashBoot はアカウントで3窓口までの枠がある（超えると月250ドルの有料枠の案内が出る）。
  AR-View の予備（`arview-gaiheki-seg`）の FlashBoot を切って枠を空けた（ユーザー承認）
- 初回ビルド: 約6分（2026-11-30）。warmup（`{"input":{"warmup":true}}` を /runsync）は3回とも `{"ok":true,"warmup":true}`
  | 場面 | 往復 | 待ち（起動） | 実行 |
  |---|---|---|---|
  | 停止から（初回） | 98.1秒 | 92.8秒 | 1.05秒 |
  | 直後 | 2.0秒 | 0.1秒 | 1.04秒 |
  | 30秒休ませた後（FlashBoot） | 3.4秒 | 1.5秒 | 1.04秒 |

未:
- 画面とAPIの公開: `node dev/deploy.mjs --publish`（付けなければ準備だけ）。公開するのは `index.html` と `app.js`、それと `functions/`。
  今の GitHub Pages から `zeni-silhouette.pages.dev` へ移る

## モデル比較（パソコン用の検証道具）
同じ動画で複数の切り抜きモデルを並べ、0.1秒ごとのタイムライン画像を `debug/out/` に書き出す。
`debug/` と `tools/.venv/`・`tools/models/` は公開しない（.gitignore）。

```
py -3.12 -m venv tools/.venv
tools/.venv/Scripts/python -m pip install mediapipe opencv-python onnxruntime
# tools/models/ に置くもの: selfie.tflite / selfie_multiclass.tflite（MediaPipe公式）、rvm_mobilenetv3_fp32.onnx（RobustVideoMatting v1.0.0 リリース）
tools/.venv/Scripts/python tools/compare.py debug/動画.mp4 --start 0 --dur 10
```
