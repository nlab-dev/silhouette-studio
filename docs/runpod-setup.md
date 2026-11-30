# RunPod（GPUの受付窓口）を作る手順

AR-View 外壁（`D:\ai_tools\AR-View gaiheki\docs\クラウド化-引き継ぎ書.md` §5-1a）で実際に作った手順を、このアプリ用に書き直したもの。
RunPod のアカウントと API キーは AR-View と同じものを使う（2026-11-30 ユーザー承認）。

## 作る前にそろっていること
- [ ] レーン3（高速化）の変更が `main` にコミットされている。RunPod は GitHub の `main` からイメージを作るため。
- [ ] `main` が GitHub（`nlab-dev/silhouette-studio`）へ push されている。
  - `worker/` と `Dockerfile.runpod` だけなら、公開中のアプリ（GitHub Pages）の見た目は変わらない。
- [ ] 手元で `worker/pipeline.py` が通る（`シルエット仕上げ_GUI.bat` で確認済み）。

## 手順（RunPod の管理画面。最初の1回だけ人が作る必要がある）
1. Serverless → **New endpoint** → **Deploy from a GitHub repository**
   - GitHub 連携は AR-View で作成済み。**Edit connection** → GitHub の App 設定 → "Only select repositories" のまま **`silhouette-studio` を追加** → Save
2. `nlab-dev/silhouette-studio` を選ぶ。Branch は **`runpod-build`**（公開中の GitHub Pages＝`main` と分けるため）、Dockerfile Path は **`Dockerfile.runpod`**
   - **"Dockerfile found"** と出れば正しい。
   - 🔴 この欄で `Ctrl+A` を押すと、文字の `a` が入る（AR-View で実際に起きた）。
3. Advanced settings の Build context は既定の `.` のまま → **Next**
   - 「Could not find runpod.serverless.start()」という警告が出るが、誤検出。**Continue anyway** で進める。
     - 理由：`worker/handler.py` は `if __name__ == '__main__':` の中で呼んでいて、Dockerfile の CMD で必ず実行される。
4. Endpoint name: **`zeni-silhouette`**、Compute type: GPU、GPU: **「24 GB PRO」（＝RTX 4090）**
5. Max workers **1**
   - 利用者は1人。同時に2本走らせない＝費用の天井。
   - Advanced settings で次のように設定する。

| 項目 | 値 |
|---|---|
| Active workers | **0**（使わない月は0円） |
| GPU count | 1 |
| Idle timeout | **10秒**（1回の処理が長いので、温めておく意味が薄い） |
| FlashBoot | **オン**（既定はオフ） |
| Execution timeout | **2400秒（40分）**（API 側の `RUNPOD_POLICY.executionTimeout` と合わせる） |

6. Container configuration → Allowed CUDA versions で **11.8 を外し、12.4 以上を全部入れる**
   - イメージが CUDA 12.4 のため。
7. **Deploy** → Builds タブで Completed になるまで待つ
   - 重みの焼き込みで数GBになる。上限は docker build 30分・全体160分。

## できたことの確かめ方（完了の条件）
1. warmup：`{"input": {"warmup": true}}` を `/runsync` に送り、`{"ok": true, "warmup": true}` が返る。
2. 短い動画で1本：R2 に置いた20秒の動画で `/run` → `/status` が COMPLETED になり、R2 に `tate.mp4` と `yoko.mp4` ができる。
   - 手元（`output/`）の出力と見比べて、人物の形が同じであること。
3. 1コマあたりの時間（応答の `stats.sec_per_frame`）を記録し、1曲の費用の見込みを更新する。

## 費用の目安（RTX 4090 = 約1.1ドル/時）
- 4分の曲1本：今は約35分なので、約0.6ドル。レーン3の高速化で下がる見込み。
- 起動待ち（コールドスタート）は1回あたり数十秒。
- 使わない月は0円。

## 作ったあとに Cloudflare Pages（`zeni-silhouette`）へ入れる値
- `RUNPOD_ENDPOINT_ID`：作ったエンドポイントのID
- `RUNPOD_API_KEY`：secret。AR-View の `.env.runpod` と同じキー。値はチャットに出さない
- 残り（`PASSPHRASE`、`R2_*`）は `functions/api/[[path]].js` の冒頭コメントを参照
