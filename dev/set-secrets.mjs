// Pages プロジェクト zeni-silhouette に秘密の値を入れる。値は画面に出さない（名前と入れた/飛ばしたかだけ出す）。
//   node dev/set-secrets.mjs
// 何度流してもよい。ファイルが無い・空の値は飛ばす（あとで鍵ができてから流し直せば足りる）。
// wrangler は使わない: アカウント②だけに効く鍵で Cloudflare API を直接呼ぶ＝別アカウントへ行きようがない。
import { readFileSync } from 'node:fs';

const ACCOUNT = 'e69c8692c5c011a11e7568af66e6a07a'; // アカウント②。これ以外には送らない
const PROJECT = 'zeni-silhouette';
const KEYS = 'D:/ai_tools/zeni-keys';
// 値の出どころ。RUNPOD_API_KEY だけは AR-View と共用（承認済み）。同じファイルの RUNPOD_ENDPOINT_ID は AR-View 用なので読まない
const SOURCES = {
  PASSPHRASE: `${KEYS}/app.env`,
  R2_ACCESS_KEY_ID: `${KEYS}/r2.env`,
  R2_SECRET_ACCESS_KEY: `${KEYS}/r2.env`,
  RUNPOD_API_KEY: 'D:/ai_tools/AR-View gaiheki/.env.runpod',
  RUNPOD_ENDPOINT_ID: `${KEYS}/runpod.env`,
};

function read(file, name) {
  let text;
  try { text = readFileSync(file, 'utf8'); } catch { return ''; }
  const line = text.split(/\r?\n/).find((l) => l.startsWith(`${name}=`));
  return line ? line.slice(name.length + 1).trim() : '';
}

const token = read(`${KEYS}/cloudflare.env`, 'CLOUDFLARE_API_TOKEN');
if (!token) throw new Error(`${KEYS}/cloudflare.env に CLOUDFLARE_API_TOKEN がありません`);

const env = {};
for (const [name, file] of Object.entries(SOURCES)) {
  const value = read(file, name);
  if (value) env[name] = { type: 'secret_text', value };
  console.log(`${value ? '入れる' : '飛ばす（値がまだ無い）'}: ${name}`);
}
if (!Object.keys(env).length) process.exit(0);

const url = `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT}/pages/projects/${PROJECT}`;
const headers = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' };
// env_vars は名前ごとに上書きされ、ここに書かない名前（R2_BUCKET など）はそのまま残る
const res = await fetch(url, { method: 'PATCH', headers, body: JSON.stringify({ deployment_configs: { production: { env_vars: env } } }) });
const body = await res.json();
if (!body.success) throw new Error(`Cloudflare が受け付けませんでした: ${JSON.stringify(body.errors)}`);

const now = (await (await fetch(url, { headers })).json()).result.deployment_configs.production;
console.log('いまの設定（秘密は種類だけ）:');
for (const [k, v] of Object.entries(now.env_vars ?? {})) console.log(`  ${k}: ${v.type === 'plain_text' ? v.value : '(secret)'}`);
console.log(`  R2バインディング: ${JSON.stringify(now.r2_buckets ?? {})}`);
