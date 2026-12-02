// Test-only TLS termination on three ephemeral loopback ports. The preview assigns its
// local backend ports during startup and reuses them after a normal down/up cycle.
import { existsSync, readFileSync } from 'node:fs';
import { connect } from 'node:net';
import path from 'node:path';
import tls from 'node:tls';

const work = process.argv[2];
const options = {
  cert: readFileSync(path.join(work, 'test.crt')),
  key: readFileSync(path.join(work, 'test.key')),
};
const origins = {};
const counts = {};
for (const service of ['gateway', 'relay', 'agentNet']) {
  counts[service] = 0;
  const server = tls.createServer(options, (client) => {
    if (service === 'agentNet' && existsSync(path.join(work, 'pause-agent-net'))) {
      client.destroy();
      return;
    }
    const ports = JSON.parse(readFileSync(path.join(work, 'ports.json')));
    const backend = connect(ports[service], '127.0.0.1', () => { counts[service]++; });
    client.on('error', () => backend.destroy());
    backend.on('error', () => client.destroy());
    client.on('close', () => backend.destroy());
    backend.on('close', () => client.destroy());
    client.pipe(backend).pipe(client);
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  origins[service] = `https://127.0.0.1:${server.address().port}`;
}
console.log(JSON.stringify(origins));
process.stdin.resume();
process.stdin.once('end', () => {
  process.stdout.write(JSON.stringify(counts) + '\n', () => process.exit(0));
});
