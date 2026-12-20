import socket
import unittest
from unittest.mock import patch

from fastapi import FastAPI

from scripts import test_fastapi_lifecycle as lifecycle


class FastApiLifecycleTests(unittest.TestCase):
    def test_bound_socket_serves_loopback_request_and_closes_on_exit(self):
        app = FastAPI()

        @app.get('/health')
        def health():
            return {'ok': True}

        listener, server, thread, base_url = lifecycle.start_local_server(app)
        self.assertEqual(base_url.split('//')[0], 'http:')
        self.assertEqual(base_url.split('//')[1].split(':')[0], '127.0.0.1')
        with socket.create_connection(('127.0.0.1', listener.getsockname()[1]), timeout=2) as conn:
            conn.sendall(b'GET /health HTTP/1.0\r\nHost: localhost\r\n\r\n')
            response = conn.recv(2048)
        self.assertIn(b'200 OK', response)
        lifecycle.stop_local_server(listener, server, thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual(listener.fileno(), -1)

    def test_start_timeout_stops_thread_and_closes_socket(self):
        import threading
        import time
        observed = []

        def delayed_start(server, *, sockets):
            observed.append((sockets[0], threading.current_thread()))
            deadline = time.monotonic() + 2
            while not server.should_exit and time.monotonic() < deadline:
                time.sleep(0.005)

        with patch.object(lifecycle.uvicorn.Server, 'run', delayed_start):
            with self.assertRaisesRegex(RuntimeError, 'failed to start'):
                lifecycle.start_local_server(FastAPI(), startup_timeout=0.05)
        (listener, thread), = observed
        self.assertFalse(thread.is_alive())
        self.assertEqual(listener.fileno(), -1)

    def test_configuration_failure_closes_bound_socket(self):
        listener = socket.socket()
        original_socket = lifecycle.socket.socket
        with patch.object(lifecycle.socket, 'socket', wraps=original_socket) as create_socket:
            create_socket.return_value = listener
            try:
                with patch.object(lifecycle.uvicorn, 'Config', side_effect=ValueError('bad config')):
                    with self.assertRaisesRegex(ValueError, 'bad config'):
                        lifecycle.start_local_server(FastAPI())
                self.assertEqual(listener.fileno(), -1)
            finally:
                listener.close()

    def test_stop_reports_a_thread_that_did_not_exit(self):
        class StuckServer:
            should_exit = False

        class StuckThread:
            def join(self, timeout):
                self.timeout = timeout

            def is_alive(self):
                return True

        listener = socket.socket()
        with self.assertRaisesRegex(RuntimeError, 'failed to stop'):
            lifecycle.stop_local_server(listener, StuckServer(), StuckThread())
        self.assertEqual(listener.fileno(), -1)


if __name__ == '__main__':
    unittest.main()
