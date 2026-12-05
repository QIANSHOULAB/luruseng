// 349 本机认方向：四个方向的得分 -> 标题在哪边（认字本身在浏览器里测：web/test/orient_349.py）
import { test } from 'node:test';
import assert from 'node:assert/strict';
import './zh.mjs';
import { pick } from '../orient.js';

const T = (side, hits, sure) => ({ side, hits, sure, score: hits * 20 + sure });

test('clear winner wins', () => {
  assert.equal(pick([T('top', 0, 4), T('left', 25, 228), T('bottom', 0, 2), T('right', 0, 29)]), 'left');
  assert.equal(pick([T('top', 15, 112), T('left', 0, 3), T('bottom', 0, 17), T('right', 0, 3)]), 'top');
});

test('no print found, or two directions close: do not turn', () => {
  assert.equal(pick([T('top', 0, 3), T('left', 0, 2), T('bottom', 0, 1), T('right', 0, 0)]), '');
  assert.equal(pick([T('top', 3, 40), T('left', 0, 2), T('bottom', 3, 38), T('right', 0, 0)]), '');
  assert.equal(pick([]), '');
});
