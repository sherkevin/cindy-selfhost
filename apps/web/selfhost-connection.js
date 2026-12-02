// The self-hosted account belongs to the paired browser, not the native Host owner.
// The bridge checks the credential with the configured Chat Server on each state read.
export function observeSelfhostConnection({ readState, onAuth, onStatus, onRecovery, online }) {
  let timer;
  let flight;
  let stopped = false;
  let connectedOnce = false;
  let status = 'connecting';
  let connection = 0;
  const update = next => {
    if (status === next) return;
    status = next;
    // Native task/session recovery cannot be used for this separate account.
    // Its group watcher refreshes the active room on recovery.
    onStatus({ status, connection, recovery: 0 });
  };
  function schedule() {
    clearTimeout(timer);
    if (!stopped) timer = setTimeout(probe, status === 'disconnected' ? 3000 : 15000);
  }
  function offline() {
    clearTimeout(timer);
    flight?.abort();
    flight = undefined;
    update('disconnected');
  }
  async function probe() {
    clearTimeout(timer);
    if (stopped || flight) return;
    if (!online()) { offline(); return; }
    const controller = new AbortController();
    flight = controller;
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const auth = await readState(controller.signal);
      if (flight !== controller) return;
      onAuth(auth);
      if (!auth?.authenticated || !auth.canEnterApp || !auth.user || !auth.dataOwnerId) {
        update('authorization-required');
        connectedOnce = false;
      } else if (status !== 'connected') {
        connection++;
        update('connected');
        if (connectedOnce) onRecovery();
        connectedOnce = true;
      }
    } catch (error) {
      if (flight !== controller) return;
      if (error?.code === 'HTTP_401' || error?.code === 'HTTP_403') {
        onAuth(null);
        connectedOnce = false;
        update('authorization-required');
      } else {
        update('disconnected');
      }
    } finally {
      clearTimeout(timeout);
      if (flight === controller) {
        flight = undefined;
        schedule();
      }
    }
  }
  function stop() {
    stopped = true;
    clearTimeout(timer);
    flight?.abort();
    flight = undefined;
  }
  void probe();
  return { reconnect: probe, offline, stop };
}
