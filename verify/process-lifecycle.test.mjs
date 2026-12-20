import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { stopChild } from './process-lifecycle.mjs';

function child() {
  const process = new EventEmitter();
  process.pid = 123;
  process.exitCode = null;
  process.signalCode = null;
  process.signals = [];
  process.kill = signal => {
    process.signals.push(signal);
    if (signal === 'SIGKILL') {
      process.signalCode = signal;
      process.emit('exit', null, signal);
    }
    return true;
  };
  return process;
}

test('escalates a child from graceful termination to forced termination', async () => {
  const proc = child();
  await stopChild(proc, { graceMs: 1, killMs: 20 });
  assert.deepEqual(proc.signals, ['SIGTERM', 'SIGKILL']);
  assert.equal(proc.signalCode, 'SIGKILL');
});

test('treats a child startup error as a completed process', async () => {
  const proc = child();
  const onError = onceProcessError(proc);
  proc.pid = undefined;
  const stopping = stopChild(proc, { graceMs: 20, killMs: 1 });
  proc.emit('error', new Error('spawn failed'));
  await assert.rejects(onError, /spawn failed/);
  await stopping;
  assert.deepEqual(proc.signals, []);
});

function onceProcessError(proc) {
  return new Promise((resolve, reject) => proc.once('error', reject).once('exit', resolve));
}

test('does not signal a child that has already exited', async () => {
  const proc = child();
  proc.exitCode = 0;
  await stopChild(proc, { graceMs: 1, killMs: 1 });
  assert.deepEqual(proc.signals, []);
});

test('reports when a child survives forced termination timeout', async () => {
  const proc = child();
  proc.kill = signal => { proc.signals.push(signal); return true; };
  await assert.rejects(stopChild(proc, { graceMs: 1, killMs: 1 }), /did not exit after forced termination/);
  assert.deepEqual(proc.signals, ['SIGTERM', 'SIGKILL']);
});
