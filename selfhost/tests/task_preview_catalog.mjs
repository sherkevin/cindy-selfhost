/**
 * Unit tests for the operator bot model catalog (apps/host/src/selfhost-web-catalog.mjs).
 *
 * The catalog is the only source of models in the self-hosted Web picker. These tests pin the
 * contract the browser relies on: a valid non-secret array is projected; absent, empty,
 * malformed or credential-bearing values make the catalog unavailable with an actionable
 * message instead of inventing models.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { CATALOG_ENV, readSelfhostBotCatalog } from '../../apps/host/src/selfhost-web-catalog.mjs';

test('a valid non-secret catalog is projected with operator names and ids intact', () => {
  const result = readSelfhostBotCatalog(JSON.stringify([
    { harness: 'claude', providerId: 'deepseek', providerName: 'DeepSeek',
      model: 'deepseek-flash', modelName: 'DeepSeek Flash' },
    { harness: 'codex', providerId: 'deepseek', model: 'deepseek-flash' },
  ]));
  assert.equal(result.ok, true);
  assert.deepEqual(result.routes, [
    { harness: 'claude', providerId: 'deepseek', providerName: 'DeepSeek',
      model: 'deepseek-flash', modelName: 'DeepSeek Flash' },
    { harness: 'codex', providerId: 'deepseek', providerName: 'deepseek',
      model: 'deepseek-flash', modelName: 'deepseek-flash' },
  ]);
});

test('duplicate routes are projected once', () => {
  const result = readSelfhostBotCatalog(JSON.stringify([
    { harness: 'claude', providerId: 'p', model: 'm' },
    { harness: 'claude', providerId: 'p', model: 'm' },
  ]));
  assert.equal(result.ok, true);
  assert.equal(result.routes.length, 1);
});

test('absent or empty configuration gives one actionable message and no models', () => {
  for (const value of [undefined, '', '   ', '[]']) {
    const result = readSelfhostBotCatalog(value);
    assert.equal(result.ok, false);
    assert.equal(result.errorCode, 'MODEL_CATALOG_UNAVAILABLE');
    assert.match(result.message, new RegExp(CATALOG_ENV));
    assert.equal('routes' in result, false);
  }
});

test('malformed JSON and malformed entries fail closed with actionable messages', () => {
  const cases = [
    ['{not json', /not valid JSON/],
    [JSON.stringify([{ harness: 'nope', providerId: 'p', model: 'm' }]), /needs harness/],
    [JSON.stringify([{ harness: 'acp', providerId: 'p', model: 'm' }]), /needs harness/],
    [JSON.stringify([{ harness: 'pi', providerId: 'p', model: 'x'.repeat(201) }]), /model/],
    [JSON.stringify([{ harness: 'claude', model: 'm' }]), /providerId/],
    [JSON.stringify([{ harness: 'claude', providerId: 'p', model: '' }]), /model/],
    [JSON.stringify([null]), /must be an object/],
  ];
  for (const [value, expected] of cases) {
    const result = readSelfhostBotCatalog(value);
    assert.equal(result.ok, false);
    assert.match(result.message, expected);
    assert.equal('routes' in result, false);
  }
});

test('credential-looking fields are rejected instead of reaching the browser', () => {
  for (const extra of [
    { apiKey: 'synthetic' },
    { 'synthetic-private-field': true },
    { token: 'synthetic' },
    { endpoint: 'https://example.invalid' },
    { headers: { authorization: 'synthetic' } },
  ]) {
    const result = readSelfhostBotCatalog(JSON.stringify([
      { harness: 'claude', providerId: 'p', model: 'm', ...extra },
    ]));
    assert.equal(result.ok, false);
    assert.match(result.message, /unsupported field/);
    assert.doesNotMatch(result.message, /synthetic/);
  }
});
