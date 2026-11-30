// 実行: node --test
import test from 'node:test';
import assert from 'node:assert/strict';
import { alignLyrics } from './align.js';

test('カタカナ/漢字の揺れがあっても各行の開始が認識区間に合う', () => {
  const lines = ['あれから僕たちは', 'ナニカを信じてこれたかな', '夜空の向こうには'];
  const segs = [
    { start: 10, end: 13, text: 'あれからぼくたちは' },
    { start: 14, end: 18, text: '何かを信じてこれたかな' },
    { start: 30, end: 33, text: '夜空の向こうには' },
  ];
  const r = alignLyrics(lines, segs, 60);
  assert.ok(r[0].start >= 10 && r[0].start < 11, `line0 ${r[0].start}`);
  assert.ok(r[1].start >= 14 && r[1].start < 16, `line1 ${r[1].start}`);
  assert.ok(r[2].start >= 30 && r[2].start < 31, `line2 ${r[2].start}`);
  assert.ok(r[1].end < 25, '間奏で長く空くときは早めに消える');
});

test('認識されなかった行は前後の間に按分され、順序が保たれる', () => {
  const lines = ['あいうえお', 'かきくけこ', 'さしすせそ'];
  const segs = [
    { start: 5, end: 7, text: 'あいうえお' },
    { start: 8, end: 9, text: 'ご視聴ありがとうございました' }, // 誤認識
    { start: 20, end: 22, text: 'さしすせそ' },
  ];
  const r = alignLyrics(lines, segs, 30);
  assert.ok(r[0].start < r[1].start && r[1].start < r[2].start);
  assert.ok(r[2].start >= 20);
});

test('認識が全く合わない/空でも落ちない', () => {
  assert.equal(alignLyrics(['あ', 'い'], [], 10).length, 2);
  assert.equal(alignLyrics([], [{ start: 0, end: 1, text: 'x' }], 10).length, 0);
});
