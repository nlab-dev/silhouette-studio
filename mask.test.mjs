import test from 'node:test';
import assert from 'node:assert/strict';
import { fillHoles } from './mask.js';

const grid = (rows) => Uint8Array.from(rows.join('').split('').map(Number));

test('輪郭の内側の穴は黒になり、外側の背景はそのまま', () => {
  const on = grid([
    '00000',
    '01110',
    '01010', // 中央の0は顔の明るい部分＝穴
    '01110',
    '00000',
  ]);
  fillHoles(on, 5, 5);
  assert.equal(on[12], 1);
  assert.equal(on[0], 0);
  assert.equal(on.reduce((s, v) => s + v, 0), 9);
});

test('画面の端につながる隙間は背景のまま', () => {
  const on = grid([
    '01010',
    '01010',
    '01110',
  ]);
  fillHoles(on, 5, 3);
  assert.equal(on[2], 0); // 上端に開いている
});

test('下の端にだけ接する隙間（襟の欠けなど）は埋まり、左右につながる背景は残る', () => {
  const on = grid([
    '00000',
    '01110',
    '01010', // 下端にだけ開いた隙間
    '01010',
  ]);
  fillHoles(on, 5, 4);
  assert.equal(on[17], 1); // 隙間の一番下も黒
  assert.equal(on[15], 0); // 左端の背景はそのまま
});
