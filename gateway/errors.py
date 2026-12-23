import json

from fastapi.responses import JSONResponse


def error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"message": message, "type": "gateway_error", "code": code}}


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(error_body(code, message), status_code=status)


def error_event(code: str, message: str) -> bytes:
    return f"data: {json.dumps(error_body(code, message))}\n\n".encode()
