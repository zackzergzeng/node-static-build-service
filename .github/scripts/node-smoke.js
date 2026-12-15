'use strict';

// Offline runtime checks run only in the credential-free verification stage.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs/promises');
const tls = require('node:tls');
const zlib = require('node:zlib');
const { Worker } = require('node:worker_threads');
const { once } = require('node:events');

async function main() {
  const [, , version, arch] = process.argv;
  assert.equal(process.version, version);
  assert.equal(process.platform, 'linux');
  assert.equal(process.arch, arch);
  assert.equal(crypto.createHash('sha256').update('abc').digest('hex'),
    'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  assert.ok(tls.rootCertificates.length > 0);
  tls.createSecureContext();
  assert.equal(new Intl.NumberFormat('zh-CN').format(12345), '12,345');
  const bytes = await fs.readFile(__filename);
  assert.deepEqual(zlib.gunzipSync(zlib.gzipSync(bytes)), bytes);
  const worker = new Worker("require('node:worker_threads').parentPort.postMessage(process.versions.uv)",
                            { eval: true });
  const [message, exit] = await Promise.all([once(worker, 'message'), once(worker, 'exit')]);
  assert.deepEqual(message, [process.versions.uv]);
  assert.deepEqual(exit, [0]);
  console.log('Passed crypto, TLS, Intl, async I/O, compression and Worker checks',
              version, arch, 'OpenSSL', process.versions.openssl, 'libuv', process.versions.uv);
}

main().catch(error => { console.error(error); process.exitCode = 1; });
