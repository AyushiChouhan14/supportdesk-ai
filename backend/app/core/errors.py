class ServiceError(Exception):
    status_code = 400
    default_detail = "Bad request"

    def __init__(self, detail: str | None = None) -> None:
        self.detail = detail or self.default_detail
        super().__init__(self.detail)

    @property
    def headers(self) -> dict[str, str]:
        return {}


class AuthenticationError(ServiceError):
    status_code = 401
    default_detail = "Not authenticated"

    @property
    def headers(self) -> dict[str, str]:
        return {"WWW-Authenticate": "Bearer"}


class PermissionDeniedError(ServiceError):
    status_code = 403
    default_detail = "You do not have permission to do this"


class NotFoundError(ServiceError):
    status_code = 404
    default_detail = "Not found"


class ConflictError(ServiceError):
    status_code = 409
    default_detail = "Already exists"


class LengthRequiredError(ServiceError):
    status_code = 411
    default_detail = "Content-Length is required"


class PayloadTooLargeError(ServiceError):
    status_code = 413
    default_detail = "The upload is too large"


class UnprocessableError(ServiceError):
    status_code = 422
    default_detail = "The request could not be processed"


class RateLimitedError(ServiceError):
    status_code = 429
    default_detail = "Too many attempts. Try again later."

    def __init__(self, retry_after: int, detail: str | None = None) -> None:
        super().__init__(detail)
        self.retry_after = max(1, retry_after)

    @property
    def headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.retry_after)}


class ServiceUnavailableError(ServiceError):
    status_code = 503
    default_detail = "Service temporarily unavailable"
