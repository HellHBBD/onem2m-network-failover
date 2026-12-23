'use strict';
// HTTP-mappable errors (error.schema.json; codes from CONTRACT §8 and the OpenAPI).

class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }

  body() {
    return { error: { code: this.code, message: this.message } };
  }
}

module.exports = {
  ApiError,
  invalid: (m = 'invalid request') => new ApiError(400, 'INVALID_REQUEST', m),
  unauthorized: () => new ApiError(401, 'UNAUTHORIZED', 'missing or invalid token'),
  testDisabled: () => new ApiError(403, 'TEST_DISABLED', 'test mode is off'),
  conflict: (m) => new ApiError(409, 'CONFLICT', m),
  notReady: (m = 'run is not ready') => new ApiError(503, 'NOT_READY', m),
  dependencyUnavailable: (m) => new ApiError(503, 'DEPENDENCY_UNAVAILABLE', m),
};
