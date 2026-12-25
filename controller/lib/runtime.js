'use strict';
// Builds the Controller runtime used by Node-RED (controller/settings.js).

const crypto = require('crypto');
const { loadSettings } = require('./config');
const { ControllerCore } = require('./core');
const { createApi } = require('./api');
const { createDeviceClient } = require('./device-client');
const { createOm2mCse } = require('./om2m-cse');
const { createJournal, attemptRow } = require('./journal');
const { MeasurementLog } = require('./measurements');
const { systemClock } = require('./time');

function createRuntime({ env = process.env, log = console } = {}) {
  const cfg = loadSettings(env);
  const { settings, testMode, acquisitionMode } = cfg;
  const { internalToken, testToken, auth } = cfg.secrets;
  const logger = { info: (m) => log.info(`[controller] ${m}`), warn: (m) => log.warn(`[controller] ${m}`),
    error: (m) => log.error(`[controller] ${m}`) };
  const journal = createJournal({ log });
  const recordTo = (receiver) => (attempt, ctx) => journal('attempt', attemptRow(attempt, ctx, receiver));
  const core = new ControllerCore({
    settings,
    cse: createOm2mCse({ baseUrl: settings.cse_base_url, originator: cfg.originator, auth,
      deviceAeName: settings.device_ae_name, controllerAeName: settings.controller_ae_name,
      onRequest: recordTo('cse'), log: logger }),
    device: createDeviceClient(settings.device_url, internalToken, { onRequest: recordTo('device') }),
    clock: systemClock,
    newId: (prefix) => `${prefix}-${crypto.randomUUID()}`,
    measurements: new MeasurementLog(),
    journal,
    log: logger,
    testMode,
    acquisitionMode,
  });
  const api = createApi(core, { testMode, testToken, internalToken, clock: systemClock });
  return { core, api, settings, testMode, acquisitionMode };
}

module.exports = { createRuntime };
