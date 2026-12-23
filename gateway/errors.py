import json

from fastapi.responses import JSONResponse, Response


class UpstreamFailure(Exception):
    """A provider failed before anything reached the client, so another attempt is safe."""

    def __init__(self, reason: str, response: Response, retry_same_provider: bool = True) -> None:
        super().__init__(reason)
        self.reason = reason
        self.response = response
        self.retry_same_provider = retry_same_provider


def error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"message": message, "type": "gateway_error", "code": code}}


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(error_body(code, message), status_code=status)


def error_event(code: str, message: str) -> bytes:
    return f"data: {json.dumps(error_body(code, message))}\n\n".encode()
