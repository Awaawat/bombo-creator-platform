function exited(child) {
  return child.exitCode !== null || child.signalCode !== null;
}

function waitForExit(child, timeoutMs) {
  if (exited(child)) return Promise.resolve();
  return new Promise(resolve => {
    const timer = setTimeout(() => finish(false), timeoutMs);
    const onExit = () => finish(true);
    const onError = () => { if (child.pid === undefined) finish(true); };
    function finish(done) {
      clearTimeout(timer);
      child.off('exit', onExit);
      child.off('error', onError);
      resolve(done);
    }
    child.once('exit', onExit);
    child.once('error', onError);
  });
}

export async function stopChild(child, { graceMs = 5000, killMs = 2000 } = {}) {
  if (exited(child)) return;
  if (child.pid === undefined) { await waitForExit(child, graceMs); return; }
  const graceful = waitForExit(child, graceMs);
  child.kill('SIGTERM');
  if (await graceful) return;
  const forced = waitForExit(child, killMs);
  child.kill('SIGKILL');
  if (!(await forced)) throw new Error('Child process did not exit after forced termination');
}
