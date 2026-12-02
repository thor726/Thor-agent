// bundle-smoke-metadata — the smoke driver's expected publisher must match
// the Identity Publisher the build actually stamps: the bare ATS subject
// for signed candidates, the same subject plus the Unsigned Publisher OID
// for unsigned ones (Microsoft Learn, "Create an unsigned MSIX package":
// an unsigned package "must include a special OID (organization ID) value
// in its Identity element in the manifest file, otherwise it won't be
// allowed to register"). Runs anywhere node runs; no Windows install needed.
//
//   node --test tests/install/e2e-assets/bundle-smoke-metadata.test.mjs
import { test } from 'node:test'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'

import { bundleIdentity, expectedPublisher } from './bundle-smoke-metadata.mjs'
import { OUT_OF_STORE_PUBLISHER, UNSIGNED_PUBLISHER_OID } from '../../../scripts/msix-shared.mjs'

const COMMIT = 'a'.repeat(40)
const UNSIGNED_PUBLISHER = `${OUT_OF_STORE_PUBLISHER}, ${UNSIGNED_PUBLISHER_OID}`

test('signed candidates expect the bare out-of-store publisher', () => {
  assert.equal(expectedPublisher(false), OUT_OF_STORE_PUBLISHER)
  assert.equal(bundleIdentity(COMMIT).publisher, OUT_OF_STORE_PUBLISHER)
})

test('unsigned candidates expect the OID publisher', () => {
  assert.equal(expectedPublisher(true), UNSIGNED_PUBLISHER)
  const identity = bundleIdentity(COMMIT, '', null, { unsigned: true })
  assert.equal(identity.publisher, UNSIGNED_PUBLISHER)
  assert.ok(identity.publisher.endsWith(`, ${UNSIGNED_PUBLISHER_OID}`),
    'the Unsigned Publisher OID must be the last field of Publisher')
})

test('the identity CLI reports the OID publisher only with --unsigned', () => {
  const script = fileURLToPath(new URL('./bundle-smoke-metadata.mjs', import.meta.url))
  const run = (args) => JSON.parse(execFileSync(process.execPath,
    [script, 'identity', '--commit', COMMIT, ...args], { encoding: 'utf8' }))
  assert.equal(run([]).publisher, OUT_OF_STORE_PUBLISHER)
  assert.equal(run(['--unsigned']).publisher, UNSIGNED_PUBLISHER)
})
