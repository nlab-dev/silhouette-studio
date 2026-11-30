// 画面とAPIを Cloudflare Pages（zeni-silhouette）へ公開する。
//   node dev/deploy.mjs          … 何をするかだけ表示（公開しない）
//   node dev/deploy.mjs --publish … 本当に公開する
// 置くのは index.html と app.js だけ（dist/ に写す）。README・docs・worker などは公開しない。
// functions/ は wrangler が作業フォルダから拾って一緒に載せる。
import { cpSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const ACCOUNT = 'e69c8692c5c011a11e7568af66e6a07a'; // アカウント②。wrangler の覚えたアカウントより優先させる
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const FILES = ['index.html', 'app.js'];
const cmd = ['--yes', 'wrangler@4', 'pages', 'deploy', 'dist', '--project-name', 'zeni-silhouette', '--branch', 'main', '--commit-dirty=true'];

rmSync(`${ROOT}dist`, { recursive: true, force: true });
mkdirSync(`${ROOT}dist`);
for (const f of FILES) cpSync(`${ROOT}${f}`, `${ROOT}dist/${f}`);
console.log(`dist/ に ${FILES.join(', ')} を用意しました`);
console.log(`公開コマンド: npx ${cmd.join(' ')}（CLOUDFLARE_ACCOUNT_ID=${ACCOUNT}）`);
if (!process.argv.includes('--publish')) {
  console.log('まだ公開していません。公開するときは --publish を付けて流してください');
  process.exit(0);
}

const line = readFileSync('D:/ai_tools/zeni-keys/cloudflare.env', 'utf8').split(/\r?\n/).find((l) => l.startsWith('CLOUDFLARE_API_TOKEN='));
const token = line?.slice('CLOUDFLARE_API_TOKEN='.length).trim();
if (!token) throw new Error('D:/ai_tools/zeni-keys/cloudflare.env に CLOUDFLARE_API_TOKEN がありません');
const r = spawnSync('npx', cmd, {
  cwd: ROOT, stdio: 'inherit', shell: process.platform === 'win32',
  env: { ...process.env, CLOUDFLARE_ACCOUNT_ID: ACCOUNT, CLOUDFLARE_API_TOKEN: token },
});
process.exit(r.status ?? 1);
