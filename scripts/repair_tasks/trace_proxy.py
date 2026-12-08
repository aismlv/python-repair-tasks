# Embedded in the evaluation notebook; observes local HTTP traffic without changing it.
import base64
import http.client
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class TraceProxy:
    """Flush every request and response chunk to disk, excluding HTTP headers/secrets."""

    def __init__(self, output, upstream_port=8000, port=8001, clock=None):
        # clock (TPU proxy runs only): buffers each response to charge virtual GPU-seconds.
        self.output = Path(output)
        self.clock = clock
        self.output.mkdir(parents=True, exist_ok=True)
        self.task_id = "startup"
        self.lock = threading.Lock()
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request_id = uuid.uuid4().hex
                task_id = recorder.task_id
                path = recorder.output / f"{task_id}.jsonl"
                clock, token, chunks = recorder.clock, None, []

                def write(event, **values):
                    row = dict(
                        event=event,
                        request_id=request_id,
                        timestamp_utc=datetime.now(timezone.utc).isoformat(),
                        **values,
                    )
                    with recorder.lock, path.open("a") as f:
                        f.write(json.dumps(row) + "\n")
                        f.flush()
                        os.fsync(f.fileno())

                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                write("request", path=self.path, body=body.decode("utf-8", errors="replace"))
                connection = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=600)
                try:
                    # Only localhost model requests are forwarded. Headers are never persisted.
                    headers = {
                        key: value
                        for key, value in self.headers.items()
                        if key.lower() not in {"host", "connection", "transfer-encoding"}
                    }
                    token = clock.begin(task_id) if clock else None
                    connection.request("POST", self.path, body=body, headers=headers)
                    response = connection.getresponse()
                    write("response_start", status=response.status)
                    if not clock:
                        self.send_response(response.status)
                        self.send_header(
                            "Content-Type", response.getheader("Content-Type", "application/json")
                        )
                        self.end_headers()
                    while chunk := response.read1(65536):
                        write(
                            "response_chunk",
                            body=chunk.decode("utf-8", errors="replace"),
                            body_b64=base64.b64encode(chunk).decode(),
                        )
                        if clock:
                            chunks.append(chunk)
                        else:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                    write("response_end")
                    if clock:
                        charge = clock.end(task_id, token, b"".join(chunks))
                        token = None
                        write("virtual_clock", **charge)
                        if not charge["delivered"]:
                            # The GPU run's hard timeout would have killed this request in flight.
                            self.close_connection = True
                            return
                        self.send_response(response.status)
                        self.send_header(
                            "Content-Type", response.getheader("Content-Type", "application/json")
                        )
                        self.end_headers()
                        self.wfile.write(b"".join(chunks))
                        self.wfile.flush()
                except Exception as exc:
                    write("error", error=f"{type(exc).__name__}: {exc}")
                    self.close_connection = True
                finally:
                    if token is not None:
                        clock.end(task_id, token, b"")
                    connection.close()

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        # The upstream server is stopped first. Join remaining handlers before
        # hashing artifacts so cancelled calls cannot append after the index.
        self.server.daemon_threads = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
