'use strict';
// Node-RED settings for the Controller AE.
// Run from the repository root:  npx node-red --settings controller/settings.js
// Required env: ONEM2M_SETTINGS_FILE, OM2M_CONTROLLER_ORIGINATOR, INTERNAL_TOKEN (and TEST_TOKEN when TEST_MODE=true). See security-config.md.
// Invalid configuration throws here, so Node-RED does not start (fail closed).

const path = require('path');
const { createRuntime } = require('./lib/runtime');
const { rawBody } = require('./lib/raw-body');

const runtime = createRuntime();
const { bind_host: bindHost, controller_url: controllerUrl } = runtime.settings;

module.exports = {
  uiHost: bindHost,
  uiPort: Number(new URL(controllerUrl).port || 80),
  userDir: path.join(__dirname, '.node-red'),          // git-ignored runtime directory
  flowFile: path.join(__dirname, 'flows.json'),
  flowFilePretty: true,
  credentialSecret: process.env.NODE_RED_CREDENTIAL_SECRET || false,
  // The editor and admin API stay off unless explicitly enabled for local development.
  httpAdminRoot: process.env.NODE_RED_EDITOR === 'true' ? '/admin' : false,
  httpNodeRoot: '/',
  httpNodeMiddleware: rawBody,                          // lib/api.js parses and validates bodies
  // Same-origin hosting of C's read-only Dashboard (dashboard/index.html at /).
  httpStatic: path.join(__dirname, '..', 'dashboard'),
  functionGlobalContext: {
    controllerApi: runtime.api,
    controllerCore: runtime.core,
  },
  logging: { console: { level: 'info', metrics: false, audit: false } },
  editorTheme: { projects: { enabled: false } },
  diagnostics: { enabled: false },
  telemetry: { enabled: false },
};
