"""The gates read a request's body before FastAPI does: a person who left in the middle of it is no fault of the server."""

import pytest
from fastapi import HTTPException, Request

from backend.app.core.api_key_scope import _json_body


async def test_a_page_left_in_the_middle_of_a_body_is_refused_not_an_exception_of_the_server():
    parts = iter([{"type": "http.request", "body": b'{"printer_id":', "more_body": True}, {"type": "http.disconnect"}])

    async def receive():
        return next(parts)

    headers = [(b"content-type", b"application/json")]
    with pytest.raises(HTTPException) as refused:
        await _json_body(Request({"type": "http", "method": "POST", "headers": headers}, receive))
    assert refused.value.status_code == 400
