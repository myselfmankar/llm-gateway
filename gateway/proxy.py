import asyncio
import re
from collections.abc import AsyncIterator, Coroutine

import httpx
from fastapi import Request
from fastapi.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from gateway.breaker import CircuitBreaker
from gateway.errors import UpstreamFailure, error_event, error_response
from gateway.metrics import RequestRecord
from gateway.tokens import is_usage_only

EVENT_END = re.compile(rb"\r?\n\r?\n")


class ClientDisconnected(Exception):
    pass


async def split_events(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    buffer = b""
    async for chunk in chunks:
        buffer += chunk
        while match := EVENT_END.search(buffer):
            yield buffer[: match.end()]
            buffer = buffer[match.end() :]
    if buffer:
        yield buffer


class RelayResponse(StreamingResponse):
    def __init__(
        self,
        upstream: httpx.Response,
        first: bytes,
        rest: AsyncIterator[bytes],
        record: RequestRecord,
        breaker: CircuitBreaker,
        hide_usage: bool,
    ) -> None:
        self._upstream = upstream
        self._record = record
        self._breaker = breaker
        self._hide_usage = hide_usage
        self._outcome = "client_disconnected"
        super().__init__(self._relay(first, rest), media_type=upstream.headers.get("content-type"))

    async def _relay(self, first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        try:
            async for event in prepend(first, rest):
                # Clients may hang up as soon as they see [DONE], so mark success before sending it.
                if event.strip() == b"data: [DONE]":
                    self._outcome = "completed"
                if not (self._hide_usage and is_usage_only(event)):
                    yield event
                self._record.counter.feed(event)
            self._outcome = "completed"
        except httpx.HTTPError:
            if self._outcome != "completed":
                self._outcome = "interrupted"
                yield error_event("upstream_interrupted", "The provider stopped mid-response")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Clean up here, not in _relay: a disconnect can leave it suspended or never started.
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self._outcome == "completed":
                self._breaker.record_success()
            elif self._outcome == "interrupted":
                self._breaker.record_failure()
                self._record.provider_failed("interrupted")
            self._record.set_outcome(self._outcome)
            try:
                await self._upstream.aclose()
            finally:
                await self._record.finish()


async def prepend(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for event in rest:
        yield event


async def forward(
    client: httpx.AsyncClient,
    request: httpx.Request,
    record: RequestRecord,
    breaker: CircuitBreaker,
    hide_usage: bool,
) -> Response:
    try:
        return await open_response(client, request, record, breaker, hide_usage)
    except httpx.TimeoutException as error:
        response = error_response(504, "upstream_timeout", "The provider took too long to respond")
        # Retrying here could make the client wait out the full timeout a second time.
        raise UpstreamFailure("timeout", response, retry_same_provider=False) from error
    except httpx.HTTPError as error:
        response = error_response(502, "upstream_unavailable", "The provider could not be reached")
        raise UpstreamFailure("connection", response) from error


async def open_response(
    client: httpx.AsyncClient,
    request: httpx.Request,
    record: RequestRecord,
    breaker: CircuitBreaker,
    hide_usage: bool,
) -> Response:
    upstream = await client.send(request, stream=True)
    relaying = False
    try:
        media_type = upstream.headers.get("content-type", "")
        if upstream.is_error or not media_type.startswith("text/event-stream"):
            content = await upstream.aread()
            response = Response(content, upstream.status_code, media_type=media_type)
            if upstream.status_code == 429 or upstream.is_server_error:
                raise UpstreamFailure("status", response)
            breaker.record_success()
            if upstream.is_error:
                record.set_outcome("upstream_error", count_tokens=False)
            else:
                record.counter.feed_response(content)
                record.set_outcome("completed")
            return response

        # Read one event before answering: until then the client can still get a real error status.
        events = split_events(upstream.aiter_bytes())
        first = await anext(events, None)
        if first is None:
            raise httpx.RemoteProtocolError("provider sent an empty stream")
        record.first_event()
        breaker.confirm_alive()
        relaying = True
        return RelayResponse(upstream, first, events, record, breaker, hide_usage)
    finally:
        if not relaying:
            await upstream.aclose()


async def wait_for_disconnect(http: Request) -> None:
    while (await http.receive())["type"] != "http.disconnect":
        pass


async def cancel_on_disconnect[T](http: Request, work: Coroutine[None, None, T]) -> T:
    task = asyncio.create_task(work)
    watcher = asyncio.create_task(wait_for_disconnect(http))
    try:
        await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            return task.result()
        raise ClientDisconnected
    finally:
        task.cancel()
        watcher.cancel()
        await asyncio.gather(task, watcher, return_exceptions=True)


async def respond(
    http: Request, work: Coroutine[None, None, Response], record: RequestRecord
) -> Response:
    response: Response | None = None
    try:
        response = await cancel_on_disconnect(http, work)
    except ClientDisconnected:
        # The provider had already started, so charge for the input it was sent.
        record.set_outcome("client_disconnected")
        response = Response(status_code=499)
    finally:
        # A relayed stream is still running here and finishes its own record.
        if not isinstance(response, RelayResponse):
            await record.finish()
    return response
