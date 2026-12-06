// 351 接着放进同一批 · 352 核对完才算一批：分批、封口、编号、接着干、翻页（core.js 里那几个函数，app.js 照这个顺序叫它们）
import './zh.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import * as C from '../core.js';

const at = (day, hhmm) => new Date(`2026-12-${String(day).padStart(2, '0')}T${hhmm}:00`).getTime();
const range = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => a + i);
let made = 0;

// 开一轮：跟 app.js 的 start 一个顺序（找接着放的那批 → 编号 → 记 work → 拿掉旧红行 → 长张数）
function round(runs, arrived, hashes, { cat = C.BUILTIN, shut = {} } = {}) {
  let run = C.joinRun(runs, cat, shut);
  if (!run) {
    made++;
    run = { id: `r${String(made).padStart(3, '0')}`, cat, at: new Date(arrived).toISOString().slice(0, 19), total: 0, width: 2, photos: [], rows: [], sealed: 0, seen: [] };
    runs.push(run);
  }
  const numbered = C.numberRound(run, hashes.map((hash) => ({ hash })));
  const work = { round: ++made, items: numbered.map(({ no, q, again }) => ({ no, qid: q.hash, hash: q.hash, again })), first: arrived, last: arrived };
  run.rows = C.dropStale(run.rows, work.items, work.round);
  C.growRun(run, work.items.map((x) => x.no), work.first, work.last);
  return { run, work, nos: work.items.map((x) => x.no) };
}
function done(run, nos) {
  for (const no of nos) { C.placeRows(run.rows, [{ no, kind: 'rec', values: {} }]); run.photos.push(no); }
}
const names = (p, n) => range(1, n).map((i) => `${p}${i}`);

test('09:06 来 4 张、干着的时候又来 4 张、11:30 又 4 张：一批 12 张', () => {
  const runs = [];
  for (const [hhmm, p] of [['09:06', 'a'], ['09:07', 'b'], ['11:30', 'c']]) {
    const r = round(runs, at(6, hhmm), names(p, 4));
    done(r.run, r.nos);
  }
  assert.equal(runs.length, 1);
  assert.deepEqual(C.runNos(runs[0]), range(1, 12));
  assert.deepEqual([runs[0].total, runs[0].width, runs[0].firstIn, runs[0].lastIn], [12, 2, at(6, '09:06'), at(6, '11:30')]);
});

test('拿出去以后再来：另起一批，号从 1 起', () => {
  const runs = [];
  const a = round(runs, at(6, '09:06'), names('a', 4));
  done(a.run, a.nos);
  a.run.sealed = at(6, '09:30');
  const b = round(runs, at(6, '09:40'), names('b', 4));
  assert.notEqual(b.run, a.run);
  assert.deepEqual(b.nos, range(1, 4));
});

test('没封口：隔 20 小时、隔两天照样接着放', () => {
  const runs = [];
  const a = round(runs, at(6, '09:00'), ['a']);
  done(a.run, a.nos);
  const b = round(runs, at(7, '05:00'), ['b']);
  done(b.run, b.nos);
  const c = round(runs, at(9, '05:00'), ['c']);
  assert.deepEqual([b.run, c.run, c.nos], [a.run, a.run, [3]]);
});

test('这版以前开的批：一律当封了', () => {
  const run = { id: '20261206_090600', cat: C.BUILTIN, at: '2026-12-06T01:06:00', rows: [], photos: [1] };
  assert.equal(C.sealed(run), true);
  assert.equal(C.joinRun([run], C.BUILTIN), null);
  assert.equal(C.joinRun([{ ...run, sealed: 0 }], C.BUILTIN).id, run.id);
});

test('封口和翻到过：手上那份旧的存回去盖不掉', () => {
  const working = { sealed: 0, seen: [1] };
  C.keepMarks(working, { sealed: 123, seen: [2] });
  assert.deepEqual(working, { sealed: 123, seen: [1, 2] });
  C.keepMarks(working, { sealed: 0 });
  assert.equal(working.sealed, 123);
  assert.equal(C.keepMarks({}, { sealed: 5 }).sealed, undefined);       // 老批本来就算封了
});

test('导出前的拦：只数带红格子、没翻到过的号', () => {
  const rec = (no, red) => ({ no, kind: 'rec', red });
  const run = { sealed: 0, seen: [1], rows: [rec(1, ['mo']), rec(2, []), rec(3, ['mo']), rec(3, ['date']), { no: 4, kind: 'blank', fill: 'red' }] };
  assert.deepEqual(C.unseenRed(run), [3]);
  assert.deepEqual(C.unseenRed({ ...run, seen: [1, 3] }), []);
  assert.deepEqual(C.unseenRed({ rows: run.rows }), []);                 // 老批没记过翻到哪：不拦
});

test('换类别另起一批；换回来还接着原来那批', () => {
  const runs = [];
  const a = round(runs, at(6, '09:00'), ['a']);
  done(a.run, a.nos);
  const b = round(runs, at(6, '09:10'), ['b'], { cat: '质检单' });
  done(b.run, b.nos);
  const c = round(runs, at(6, '09:20'), ['c']);
  assert.notEqual(b.run, a.run);
  assert.equal(c.run, a.run);
  assert.deepEqual(c.nos, [2]);
});

test('删掉最近那批以后另起一批，不往更早的批里倒着放', () => {
  const runs = [];
  const old = round(runs, at(6, '08:00'), ['a']);              // 更早的一批（老版本切出来的）
  done(old.run, old.nos);
  old.run.sealed = 1;
  const last = round(runs, at(6, '09:00'), ['b']);
  old.run.sealed = 0;
  done(last.run, last.nos);
  const shut = { [C.BUILTIN]: C.lastIn(last.run) };            // app.js 删一批时记这个
  runs.splice(runs.indexOf(last.run), 1);
  const next = round(runs, at(6, '09:30'), ['c'], { shut });
  assert.notEqual(next.run, old.run);
  assert.deepEqual(next.nos, [1]);
  done(next.run, next.nos);
  assert.equal(C.joinRun(runs, C.BUILTIN, shut), next.run);   // 删完另起的那批照常接着放
  assert.equal(C.joinRun([old.run], C.BUILTIN, { [C.BUILTIN]: C.lastIn(old.run) - 1 }), old.run);
});

test('接着放的那一轮干到一半被关：重开以后编号连着、不撞', () => {
  const runs = [];
  const a = round(runs, at(6, '09:00'), names('a', 8));
  done(a.run, a.nos);
  const b = round(runs, at(6, '11:00'), names('b', 4));
  assert.deepEqual(b.nos, [9, 10, 11, 12]);
  done(b.run, [10]);                                            // 只认完了 10 号就被关了
  b.run.rows = C.dropStale(b.run.rows, b.work.items, b.work.round);
  const plan = C.resumePlan(b.work.items, b.run.rows, () => true);
  assert.deepEqual(plan.done.map((x) => x.no), [10]);
  assert.deepEqual(plan.todo.map((x) => x.no), [9, 11, 12]);
  done(b.run, [9, 11, 12]);
  assert.deepEqual(b.run.rows.map((r) => r.no), range(1, 12));
  assert.deepEqual(round(runs, at(6, '12:00'), ['z']).nos, [13]);
});

test('记下了这一轮、那批还没存就被关：重开按记下的号长上去', () => {
  const run = { id: 'x', cat: C.BUILTIN, at: '2026-12-06T01:00:00', total: 8, width: 2, photos: range(1, 8), rows: range(1, 8).map((no) => ({ no, kind: 'rec' })) };
  C.growRun(run, [9, 10, 11, 12], 1000, 2000);
  assert.deepEqual([run.total, run.lastIn, run.firstIn], [12, 2000, undefined]);   // 老批不改开头时间
});

test('停了、认失败的照片接着放进这批：用回原来的号，红行不留两份', () => {
  const runs = [];
  const a = round(runs, at(6, '09:00'), ['a', 'b', 'c']);
  done(a.run, [1]);
  C.placeRows(a.run.rows, [{ no: 2, kind: 'blank', retry: true, hash: 'b', round: a.work.round }]);
  C.placeRows(a.run.rows, [{ no: 3, kind: 'blank', left: true, hash: 'c', round: a.work.round }]);
  const b = round(runs, at(6, '10:00'), ['d', 'c', 'b']);
  assert.equal(b.run, a.run);
  assert.deepEqual(b.work.items.map((x) => [x.no, x.hash]), [[2, 'b'], [3, 'c'], [4, 'd']]);
  assert.deepEqual(b.run.rows.map((r) => r.no), [1]);
  // 这一轮里又认失败了一张、页面被关：重开不能把这一轮自己记的红行抹掉
  C.placeRows(b.run.rows, [{ no: 2, kind: 'blank', retry: true, hash: 'b', round: b.work.round }]);
  b.run.rows = C.dropStale(b.run.rows, b.work.items, b.work.round);
  assert.deepEqual(C.resumePlan(b.work.items, b.run.rows, () => true).retry.map((x) => x.no), [2]);
});

test('接着放进来：互相看一眼只改这一轮的，以前认好的格子不动', () => {
  const mk = (no, extra) => ({ no, kind: 'rec', red: ['machine'], orange: [], notes: 'MACHINE VM-1X 公司没有这台机', human: [],
    values: { mo: 5, machine: 'VM-1X' }, ctx: { machine: { read: 'VM-1X', guess: '', cands: [] } }, ...extra });
  const seen = { no: 9, kind: 'rec', red: [], orange: [], values: { mo: 5, machine: 'VM-07' } };
  const rows = [mk(1), mk(8), seen];
  C.settle(rows, new Set([8, 9]));
  assert.equal(rows[0].values.machine, 'VM-1X');
  assert.equal(rows[1].values.machine, 'VM-07');
});

test('核对跨批翻页：最后一张往后进下一批第 1 张，第 1 张往前进上一批最后一张', () => {
  const batches = [{ id: '1', nos: [1, 2, 3, 4] }, { id: '2', nos: [] }, { id: '3', nos: [1, 2, 5] }];
  assert.deepEqual(C.nextBatch(batches, '1', 1), { id: '3', no: 1 });
  assert.deepEqual(C.nextBatch(batches, '3', -1), { id: '1', no: 4 });
  assert.equal(C.nextBatch(batches, '3', 1), null);
  assert.equal(C.nextBatch(batches, '1', -1), null);
  assert.deepEqual(C.nextBatch(batches, '2', 1), { id: '3', no: 1 });
});
