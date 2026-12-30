"""Local-only TCP to Unix relay, without publishing Docker ports."""

import asyncio
import sys
from pathlib import Path


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def relay(reader, writer):
    try:
        upstream, peer = await asyncio.open_unix_connection(Path("edge/https.sock"))
    except OSError:
        writer.close()
        return
    tasks = [asyncio.create_task(copy(reader, peer)), asyncio.create_task(copy(upstream, writer))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        peer.close()


async def main():
    server = await asyncio.start_server(relay, "127.0.0.1", int(sys.argv[1]))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
