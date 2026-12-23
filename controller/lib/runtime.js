'use strict';
// Builds the Controller runtime used by Node-RED (controller/settings.js).

const { loadSettings } = require('./config');
const { ControllerCore } = require('./core');
const { createApi } = require('./api');
const { createDeviceClient } = require('./device-client');
const { MeasurementLog } = require('./measurements');
const { systemClock } = require('./time');
const crypto = require('crypto');

/**
 * Placeholder CSE port until the OM2M HTTP binding is verified (platform-preflight.md, owner A).
 * Every call fails, so start() reports DEPENDENCY_UNAVAILABLE instead of pretending to work.
 */
function unconfiguredCse(reason) {
  const fail = () => Promise.reject(new Error(reason));
  return { createCin: fail, getLatest: fail, listCins: fail };
}

function createRuntime({ env = process.env, cse, log = console } = {}) {
  const cfg = loadSettings(env);
  const { internalToken, testToken } = cfg.secrets;
  const port = cse || unconfiguredCse(cfg.cseConfigured
    ? 'OM2M HTTP binding not implemented yet (waiting for platform verification)'
    : 'cse_base_url is still the example placeholder');
  const core = new ControllerCore({
    settings: cfg.settings,
    cse: port,
    device: createDeviceClient(cfg.settings.device_url, internalToken),
    clock: systemClock,
    newId: (prefix) => `${prefix}-${crypto.randomUUID()}`,
    measurements: new MeasurementLog(),
    log: { info: (m) => log.info(`[controller] ${m}`), warn: (m) => log.warn(`[controller] ${m}`),
      error: (m) => log.error(`[controller] ${m}`) },
    testMode: cfg.testMode,
    acquisitionMode: cfg.acquisitionMode,
  });
  const api = createApi(core, { testMode: cfg.testMode, testToken, internalToken, clock: systemClock });
  return { core, api, settings: cfg.settings, testMode: cfg.testMode, acquisitionMode: cfg.acquisitionMode };
}

module.exports = { createRuntime, unconfiguredCse };
