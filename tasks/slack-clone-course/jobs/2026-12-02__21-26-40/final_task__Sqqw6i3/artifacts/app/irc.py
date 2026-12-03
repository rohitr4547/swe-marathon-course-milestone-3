import asyncio
async def handle(reader, writer):
    try:
        while True:
            line=await reader.readline()
            if not line: break
            if line.upper().startswith(b'PING'):
                writer.write(b'PONG :huddle\r\n')
                await writer.drain()
    finally:
        writer.close()
        try: await writer.wait_closed()
        except: pass
async def main():
    server=await asyncio.start_server(handle,'0.0.0.0',6667)
    async with server:
        await server.serve_forever()
asyncio.run(main())
