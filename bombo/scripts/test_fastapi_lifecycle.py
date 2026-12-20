"""Isolated local Uvicorn lifecycle for the creator HTTP verifier."""
import socket
import time
from threading import Thread

import uvicorn


def start_local_server(app, *, startup_timeout=10):
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.1', 0))
    listener.listen(128)
    listener.setblocking(False)
    server = None
    thread = None
    try:
        port = listener.getsockname()[1]
        config = uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error', lifespan='off')
        server = uvicorn.Server(config)
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + startup_timeout
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        if not server.started:
            raise RuntimeError('FastAPI E2E listener failed to start')
        return listener, server, thread, f'http://127.0.0.1:{port}'
    except BaseException:
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=10)
        listener.close()
        raise


def stop_local_server(listener, server, thread):
    server.should_exit = True
    thread.join(timeout=10)
    listener.close()
    if thread.is_alive():
        raise RuntimeError('FastAPI E2E listener failed to stop')
