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
