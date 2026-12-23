"""HTTP-mappable errors (error.schema.json; codes from CONTRACT §8 and the OpenAPI)."""


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def invalid(message: str) -> ApiError:
    return ApiError(400, "INVALID_REQUEST", message)


def unauthorized() -> ApiError:
    return ApiError(401, "UNAUTHORIZED", "missing or invalid token")


def test_disabled() -> ApiError:
    return ApiError(403, "TEST_DISABLED", "test mode is off")


def conflict(message: str) -> ApiError:
    return ApiError(409, "CONFLICT", message)


def not_ready(message: str = "run is not ready") -> ApiError:
    return ApiError(503, "NOT_READY", message)


def dependency_unavailable(message: str) -> ApiError:
    return ApiError(503, "DEPENDENCY_UNAVAILABLE", message)
