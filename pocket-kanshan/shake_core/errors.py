class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after

    def body(self) -> dict:
        error = {"code": self.code, "message": self.message}
        if self.retry_after is not None:
            error["retry_after_seconds"] = self.retry_after
        return {"error": error}


def upstream_error(retry_after: int = 5) -> ApiError:
    return ApiError(503, "UPSTREAM_UNAVAILABLE", "这次遇见花了点时间，请稍后再试", retry_after)


def invalid_request() -> ApiError:
    return ApiError(400, "INVALID_REQUEST", "请求参数不正确")


def not_found(history=False) -> ApiError:
    return ApiError(
        404, "HISTORY_NOT_FOUND" if history else "ENCOUNTER_NOT_FOUND", "内容不存在或已不可用"
    )
