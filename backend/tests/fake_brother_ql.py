"""A fake Brother QL printer on a local port, for the label sender's tests (spec G04 N29)."""

from __future__ import annotations

import asyncio


def status_block(
    *,
    width=62,
    media=0x0A,
    length=0,
    err1=0,
    err2=0,
    status_type=0x00,
    phase=0x00,
    notification=0x00,
) -> bytes:
    block = bytearray(32)
    block[0:3] = b"\x80\x20\x42"
    block[3] = 0x34
    block[4] = 0x38
    block[5] = block[6] = 0x30
    block[8], block[9], block[10], block[11] = err1, err2, width, media
    block[17], block[18], block[19], block[22] = length, status_type, phase, notification
    return bytes(block)


class FakePrinter:
    """Answers the status request, then confirms ``confirm`` pages once the job is in."""

    def __init__(self, *, reply: bytes | None, confirm: int, job_size: int, hang_up_after: int | None = None):
        self.reply = reply
        self.confirm = confirm
        self.job_size = job_size
        self.hang_up_after = hang_up_after
        self.received = bytearray()
        self.server: asyncio.base_events.Server | None = None

    async def __aenter__(self) -> FakePrinter:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    @property
    def port(self) -> int:
        assert self.server is not None
        return self.server.sockets[0].getsockname()[1]

    @property
    def job_bytes(self) -> int:
        # What came after the status request (invalidate + initialise + ESC i S).
        return max(0, len(self.received) - 405)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        answered = confirmed = False
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                self.received += chunk
                if not answered and b"\x1biS" in self.received:
                    answered = True
                    if self.reply is not None:
                        writer.write(self.reply)
                        await writer.drain()
                if not confirmed and self.job_bytes >= self.job_size:
                    confirmed = True
                    for page in range(self.confirm):
                        if self.hang_up_after is not None and page == self.hang_up_after:
                            writer.close()
                            return
                        writer.write(status_block(status_type=0x01))
                    await writer.drain()
        finally:
            writer.close()
