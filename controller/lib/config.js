'use strict';
// Controller settings (docs/development/security-config.md). Mirrors device_agent/config.py.

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..');
const EXAMPLE = path.join(ROOT, 'config', 'settings.example.json');
const PLACEHOLDER = 'EXAMPLE_CSE_BASE_REPLACE';
const CONTAINERS = ['telemetry', 'commands', 'acknowledgements', 'state', 'alarms', 'audit'];
const CONTRACT_VALUES = {
  telemetry_interval_ms: 1000,
  latency_threshold_ms: 100,
  packet_loss_threshold_pct: 10,
  consecutive_abnormal_samples: 3,
  freshness_ms: 3000,
  ack_timeout_ms: 5000,
};
const PROTOCOL_HEADERS = new Set(['x-m2m-origin', 'x-m2m-ri', 'content-type', 'accept']);

class ConfigError extends Error {}

function checkOrigin(name, value) {
  let u;
  try {
    u = new URL(value);
  } catch (e) {
    throw new ConfigError(`${name} must be a URL`);
  }
  if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password || u.search || u.hash ||
      !['', '/'].includes(u.pathname)) {
    throw new ConfigError(`${name} must be a plain http(s) origin`);
  }
}

function loadSettings(env = process.env, examplePath = EXAMPLE) {
  const data = JSON.parse(fs.readFileSync(examplePath, 'utf8'));
  if (env.ONEM2M_SETTINGS_FILE) {
    const override = JSON.parse(fs.readFileSync(env.ONEM2M_SETTINGS_FILE, 'utf8'));
    if (!override || typeof override !== 'object' || Array.isArray(override)) throw new ConfigError('settings file must be an object');
    const unknown = Object.keys(override).filter((k) => !(k in data));
    if (unknown.length) throw new ConfigError(`unknown settings keys: ${unknown.join(', ')}`);
    Object.assign(data, override);
  }
  for (const [k, v] of Object.entries(CONTRACT_VALUES)) {
    if (data[k] !== v) throw new ConfigError(`${k} is a contract value and must be ${v}`);
  }
  checkOrigin('controller_url', data.controller_url);
  checkOrigin('device_url', data.device_url);
  for (const k of ['device_ae_name', 'controller_ae_name', 'bind_host', 'cse_base_url']) {
    if (typeof data[k] !== 'string' || !data[k]) throw new ConfigError(`${k} must be a non-empty string`);
  }
  const mni = data.mni;
  if (!mni || CONTAINERS.some((c) => !(c in mni)) || Object.keys(mni).length !== CONTAINERS.length) {
    throw new ConfigError('mni must define every application container');
  }
  for (const [k, v] of Object.entries(mni)) {
    if (!Number.isInteger(v) || v < 1 || v > 1000) throw new ConfigError(`mni.${k} must be an integer in 1..1000`);
  }

  const rawTest = env.TEST_MODE || 'false';
  if (!['true', 'false'].includes(rawTest)) throw new ConfigError("TEST_MODE must be 'true' or 'false'");
  const testMode = rawTest === 'true';
  const mode = env.TELEMETRY_ACQUISITION_MODE || 'notification';
  if (!['notification', 'polling'].includes(mode)) throw new ConfigError('TELEMETRY_ACQUISITION_MODE must be notification or polling');
  if (mode === 'polling' && !testMode) throw new ConfigError('polling acquisition requires TEST_MODE=true');
  const internalToken = env.INTERNAL_TOKEN || '';
  if (!internalToken) throw new ConfigError('INTERNAL_TOKEN must be set and non-empty');
  const testToken = env.TEST_TOKEN || null;
  if (testMode && (!testToken || testToken === internalToken)) {
    throw new ConfigError('TEST_TOKEN must be set and differ from INTERNAL_TOKEN when TEST_MODE=true');
  }
  let auth = null;
  if (env.OM2M_CONTROLLER_AUTH_HEADERS) {
    try {
      auth = JSON.parse(env.OM2M_CONTROLLER_AUTH_HEADERS);
    } catch (e) {
      throw new ConfigError('OM2M_CONTROLLER_AUTH_HEADERS must be a JSON object');
    }
    if (!auth || typeof auth !== 'object' || Array.isArray(auth) ||
        Object.entries(auth).some(([k, v]) => typeof v !== 'string' || PROTOCOL_HEADERS.has(k.toLowerCase()))) {
      throw new ConfigError('OM2M_CONTROLLER_AUTH_HEADERS must map strings and not override protocol headers');
    }
  }

  const originator = (env.OM2M_CONTROLLER_ORIGINATOR || '').trim();
  if (!originator) throw new ConfigError('OM2M_CONTROLLER_ORIGINATOR must be set');
  if (data.cse_base_url.includes(PLACEHOLDER)) {
    throw new ConfigError('cse_base_url is still the example placeholder; set ONEM2M_SETTINGS_FILE');
  }

  const result = {
    settings: { ...data, mni: { ...mni } },
    testMode,
    acquisitionMode: mode,
    originator,
  };
  // Non-enumerable so the object can be logged or serialized without leaking secrets.
  Object.defineProperty(result, 'secrets', { value: { internalToken, testToken, auth }, enumerable: false });
  return result;
}

module.exports = { loadSettings, ConfigError, CONTRACT_VALUES };
