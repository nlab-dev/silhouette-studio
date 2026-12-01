import test from 'node:test';
import assert from 'node:assert/strict';
import { onRequest, presign } from './functions/api/[[path]].js';
import { MemBucket, mockRunpod } from './dev/mock-server.mjs';

// AWS公式の例（S3 "Authenticating Requests: Using Query Parameters" の GET test.txt）と同じ署名になること
test('presign matches the AWS SigV4 example', async () => {
  const url = await presign({
    method: 'GET', origin: 'https://examplebucket.s3.amazonaws.com', path: '/test.txt', region: 'us-east-1',
    keyId: 'AKIAIOSFODNN7EXAMPLE', secret: 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', expires: 86400, now: new Date('2013-05-24T00:00:00Z'),
  });
  assert.match(url, /X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404$/);
});

function setup(extra = {}) {
  const bucket = new MemBucket();
  const calls = [];
  const rp = mockRunpod(bucket, () => { throw new Error('外部へ出ようとした'); });
  globalThis.fetch = async (url, init) => { calls.push({ url: String(url), body: init?.body && JSON.parse(init.body) }); return rp(url, init); };
  const env = {
    PASSPHRASE: 'pass', RUNPOD_API_KEY: 'rk', RUNPOD_ENDPOINT_ID: 'ep', R2_ACCOUNT_ID: 'acc', R2_BUCKET: 'zeni',
    R2_ACCESS_KEY_ID: 'k', R2_SECRET_ACCESS_KEY: 's', BUCKET: bucket, ...extra,
  };
  const call = async (method, path, body, pass = 'pass') => {
    const r = await onRequest({ env, request: new Request(`https://x${path}`, { method, headers: { Authorization: `Bearer ${pass}` }, body: body && JSON.stringify(body) }) });
    return { status: r.status, body: await r.json() };
  };
  return { bucket, calls, call, env };
}
const putVideo = (bucket, id, n = 10) => bucket.put(`in/${id}/video`, new Uint8Array(n));

test('rejects a wrong passphrase and an unconfigured server', async () => {
  const { call } = setup();
  assert.equal((await call('POST', '/api/jobs', null, 'nope')).status, 401);
  assert.equal((await call('POST', '/api/jobs', null, '')).status, 401);
  assert.equal((await setup({ PASSPHRASE: '' }).call('POST', '/api/jobs')).status, 503);
});

test('full flow: create → upload → run → progress → done', async (t) => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-11-30T00:00:00Z') });
  const { bucket, calls, call } = setup();
  const c = await call('POST', '/api/jobs');
  assert.equal(c.status, 200);
  const id = c.body.job_id;
  assert.match(c.body.upload.video, new RegExp(`^https://acc\\.r2\\.cloudflarestorage\\.com/zeni/in/${id}/video\\?.*X-Amz-Expires=3600&`));

  assert.equal((await call('GET', `/api/jobs/${id}`)).body.state, 'waiting_upload');
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { preset: '桜' }, lyrics: [] })).status, 400, '動画がまだ無い');
  await putVideo(bucket, id);

  const r = await call('POST', `/api/jobs/${id}/run`, { background: { preset: '桜' }, lyrics: ['あ', 'い'] });
  assert.equal(r.status, 202);
  const sent = calls.at(-1);
  assert.equal(sent.url, 'https://api.runpod.ai/v2/ep/run');
  assert.deepEqual(Object.keys(sent.body.input).sort(), ['background', 'job_id', 'keep_mic', 'lyrics', 'mode', 'outputs', 'video_url']);
  assert.equal(sent.body.input.job_id, id);
  assert.deepEqual(sent.body.input.background, { preset: '桜' });
  assert.deepEqual(sent.body.input.lyrics, ['あ', 'い']);
  assert.equal(sent.body.input.keep_mic, false, '省略時はマイクを残さない');
  assert.equal(sent.body.input.mode, 'quality', '省略時は高品質');
  assert.match(sent.body.input.outputs.tate, /\/zeni\/out\/.+\/tate\.mp4\?/);
  assert.ok(sent.body.policy.executionTimeout > 0);
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { preset: '桜' } })).status, 409, '二重実行しない');

  assert.equal((await call('GET', `/api/jobs/${id}`)).body.state, 'queued');
  t.mock.timers.tick(6000);
  assert.deepEqual((await call('GET', `/api/jobs/${id}`)).body, { state: 'running', stage: 'video', progress: 1 / 6 });
  t.mock.timers.tick(6000);
  const d = await call('GET', `/api/jobs/${id}`);
  assert.equal(d.body.state, 'done');
  assert.equal(d.body.duration, 12.3);
  assert.match(d.body.outputs.yoko, /\/zeni\/out\/.+\/yoko\.mp4\?.*X-Amz-Expires=3600/);
  assert.equal(await bucket.head(`in/${id}/video`), null, '完成後に元動画を消す');

  const n = calls.length;
  assert.equal((await call('GET', `/api/jobs/${id}`)).body.state, 'done');
  assert.equal(calls.length, n, '完了後はRunPodに聞きに行かない');
});

test('photo background is passed as a signed GET', async () => {
  const { bucket, calls, call } = setup();
  const id = (await call('POST', '/api/jobs')).body.job_id;
  await putVideo(bucket, id);
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { image: true } })).status, 400, '写真が無い');
  await bucket.put(`in/${id}/bg`, new Uint8Array(5));
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { image: true } })).status, 202);
  assert.match(calls.at(-1).body.input.background.image_url, new RegExp(`/zeni/in/${id}/bg\\?`));
});

test('keep_mic and mode are checked and passed to RunPod', async () => {
  const { bucket, calls, call } = setup();
  const id = (await call('POST', '/api/jobs')).body.job_id;
  await putVideo(bucket, id);
  const bg = { preset: '夜空' };
  for (const bad of [{ keep_mic: 'true' }, { keep_mic: 1 }, { keep_mic: null }, { mode: 'turbo' }, { mode: 'QUALITY' }, { mode: 1 }, { mode: null }]) {
    assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: bg, ...bad })).status, 400, JSON.stringify(bad));
  }
  assert.equal(calls.length, 0, '400 のときは RunPod を呼ばない');
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: bg, keep_mic: true, mode: 'max' })).status, 202);
  assert.equal(calls.at(-1).body.input.keep_mic, true);
  assert.equal(calls.at(-1).body.input.mode, 'max');
  const id2 = (await call('POST', '/api/jobs')).body.job_id;
  await putVideo(bucket, id2);
  assert.equal((await call('POST', `/api/jobs/${id2}/run`, { background: bg, mode: 'fast' })).status, 202, '古い画面の「速い」');
  assert.equal(calls.at(-1).body.input.mode, 'quality', '古い指定は今の標準で受ける');
});

test('validates input', async () => {
  const { bucket, call } = setup();
  const id = (await call('POST', '/api/jobs')).body.job_id;
  await putVideo(bucket, id);
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { preset: '海' } })).status, 400);
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { preset: '桜' }, lyrics: ['x'.repeat(101)] })).status, 400);
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { preset: '桜' }, lyrics: Array(301).fill('a') })).status, 400);
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { preset: '桜' }, lyrics: [1] })).status, 400);
  assert.equal((await call('GET', '/api/jobs/../secret')).status, 404);
  assert.equal((await call('GET', '/api/jobs/not-a-uuid')).status, 404);
  assert.equal((await call('GET', `/api/jobs/${crypto.randomUUID()}`)).status, 404);
  await bucket.put(`in/${id}/video`, new Uint8Array(0));
  bucket.objects.get(`in/${id}/video`).size = 3 * 1024 ** 3;
  assert.equal((await call('POST', `/api/jobs/${id}/run`, { background: { preset: '桜' } })).status, 413);
});

test('daily limit counts jobs from the last 24h', async (t) => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-11-30T00:00:00Z') });
  const { call } = setup({ MAX_PER_DAY: '2' });
  assert.equal((await call('POST', '/api/jobs')).status, 200);
  assert.equal((await call('POST', '/api/jobs')).status, 200);
  assert.equal((await call('POST', '/api/jobs')).status, 429);
  t.mock.timers.tick(86400_000 + 1);
  assert.equal((await call('POST', '/api/jobs')).status, 200);
});

test('after RunPod forgot the job, finished outputs in R2 still count as done', async () => {
  const { bucket, call } = setup();
  const id = (await call('POST', '/api/jobs')).body.job_id;
  await bucket.put(`jobs/${id}`, '', { customMetadata: { rp: 'gone' } });
  assert.equal((await call('GET', `/api/jobs/${id}`)).body.state, 'error');
  await bucket.put(`out/${id}/tate.mp4`, new Uint8Array(1));
  await bucket.put(`out/${id}/yoko.mp4`, new Uint8Array(1));
  assert.equal((await call('GET', `/api/jobs/${id}`)).body.state, 'done');
});

test('RunPod failure is reported', async () => {
  const { bucket, call } = setup();
  const id = (await call('POST', '/api/jobs')).body.job_id;
  await bucket.put(`jobs/${id}`, '', { customMetadata: { rp: 'x' } });
  globalThis.fetch = async () => new Response(JSON.stringify({ status: 'COMPLETED', output: { ok: false, error: 'ValueError: 壊れた動画' } }));
  assert.deepEqual((await call('GET', `/api/jobs/${id}`)).body, { state: 'error', error: 'ValueError: 壊れた動画' });
  globalThis.fetch = async () => new Response(JSON.stringify({ status: 'IN_PROGRESS', output: '{"stage":"lyrics","progress":0.5}' }));
  assert.deepEqual((await call('GET', `/api/jobs/${id}`)).body, { state: 'running', stage: 'lyrics', progress: 0.5 });
});
