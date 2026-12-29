"""Fingerprint transport regressions, using socket pairs and synthetic jobs only."""
import http.client
import io
import socket
import threading
import time
from contextlib import contextmanager

import pytest

import fingerprint as fp


@contextmanager
def response_pair(body, *, chunked=True):
    reader, writer = socket.socketpair()
    reader.settimeout(2)
    header = b"Transfer-Encoding: chunked" if chunked else b"Content-Length: " + str(len(body)).encode()
    writer.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n" + header + b"\r\n\r\n" + body)
    response = http.client.HTTPResponse(reader)
    response.begin()
    try:
        yield response, reader, writer
    finally:
        response.close()
        reader.close()
        writer.close()


@pytest.mark.parametrize("split", [False, True])
def test_collect_drains_buffered_http_chunks_without_waiting_for_network(monkeypatch, split):
    frames = [b'data: {"type":"response.created","response":{"model":"m"}}\n\n',
              b'data: {"type":"response.output_text.delta","delta":"1 2 3"}\n\n',
              b'data: [DONE]\n\n']
    chunks = frames if split else [b"".join(frames)]
    wire = b"".join(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n" for chunk in chunks) + b"0\r\n\r\n"
    with response_pair(wire) as (response, reader, _):
        monkeypatch.setattr(fp, "_open", lambda *a, **k: (reader, response))
        sample = fp.Sample()
        result = fp.collect("", "responses", "m", "prompt", 3, sample, "",
                            timeout_ms=150, total_ms=2000, max_chars=10000)
    assert not result.stop and sample.state == "done"
    assert sample.text == "1 2 3" and sample.count == 3 and not sample.error


@pytest.mark.parametrize("ending", [b"3\r\nabc\r\n", b"3\r\nabc\r\n4", b"3\r\nabc\r\n0\r\nX-Trailer:"])
@pytest.mark.parametrize("stop", ["cancel", "quiet", "deadline"])
def test_partial_chunk_framing_respects_cancellation_and_deadlines(ending, stop):
    cancel = fp.Cancel()
    timer = threading.Timer(.05, cancel.set)
    with response_pair(ending) as (response, _, _):
        if stop == "cancel":
            timer.start()
        start = time.monotonic()
        try:
            error = {"cancel": fp.Cancelled, "quiet": fp._Quiet, "deadline": fp._Deadline}[stop]
            with pytest.raises(error):
                list(fp._lines(response, cancel, start, .15 if stop == "quiet" else 3,
                               .15 if stop == "deadline" else 4))
            assert time.monotonic() - start < 1.5
        finally:
            timer.cancel()


@pytest.mark.parametrize("stop", ["quiet", "deadline"])
def test_data_arriving_after_a_deadline_cannot_reset_the_clock(stop):
    with response_pair(b"") as (response, _, writer):
        timer = threading.Timer(.25, lambda: writer.sendall(b"2\r\nx\n\r\n0\r\n\r\n"))
        timer.start()
        try:
            lines = fp._lines(response, None, time.monotonic(), .1 if stop == "quiet" else 2,
                              .1 if stop == "deadline" else 2)
            with pytest.raises(fp._Quiet if stop == "quiet" else fp._Deadline):
                next(lines)
        finally:
            timer.cancel()
            timer.join()


def test_cancel_is_checked_between_buffered_lines():
    cancel = fp.Cancel()
    with response_pair(b"first\nsecond\n", chunked=False) as (response, _, _):
        lines = fp._lines(response, cancel, time.monotonic(), 1, 2)
        assert next(lines) == b"first"
        cancel.set()
        with pytest.raises(fp.Cancelled):
            next(lines)


def test_tls_pending_plaintext_and_want_read_do_not_stall(monkeypatch):
    body = b"data: first\n\ndata: last\n\n"

    class TLS:
        timeout = 2
        delayed = False

        def __init__(self):
            self.data = bytearray(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)

        def makefile(self, mode):
            return io.BufferedReader(SocketData(self), buffer_size=8)

        def pending(self):
            return len(self.data)

        def gettimeout(self):
            return self.timeout

        def fileno(self):
            return 1

        def setblocking(self, block):
            self.timeout = None if block else 0

        def settimeout(self, timeout):
            self.timeout = timeout

    class SocketData(io.RawIOBase):
        def __init__(self, sock):
            self.sock = sock

        def readable(self):
            return True

        def readinto(self, buffer):
            if self.sock.delayed:
                self.sock.delayed = False
                raise fp.ssl.SSLWantReadError()
            size = min(len(buffer), 3, len(self.sock.data))
            buffer[:size] = self.sock.data[:size]
            del self.sock.data[:size]
            return size

    sock = TLS()
    response = http.client.HTTPResponse(sock)
    response.begin()
    raw = response.fp.raw
    original = raw.readinto
    sock.delayed = True
    monkeypatch.setattr(fp, "_socket_of", lambda _: sock)
    monkeypatch.setattr(fp.ssl, "SSLSocket", TLS)
    monkeypatch.setattr(fp.select, "select", lambda *a: pytest.fail("plaintext already pending in TLS"))
    try:
        assert list(fp._lines(response, None, time.monotonic(), 1, 2)) == body.split(b"\n")[:-1]
        assert sock.timeout == 2 and raw.readinto == original
    finally:
        response.close()


@pytest.mark.parametrize("mode", ["router", "custom"])
@pytest.mark.parametrize("node", [None, "v20.19.1", "broken", "timeout"])
def test_unusable_node_fails_before_install_or_provider_samples(monkeypatch, tmp_path, mode, node):
    def version(command, **kwargs):
        if node == "broken":
            raise OSError("not executable")
        if node == "timeout":
            raise fp.subprocess.TimeoutExpired(command, 5)
        return fp.subprocess.CompletedProcess(command, 0, stdout=node.encode(), stderr=b"")

    monkeypatch.setattr(fp.app_paths, "which_on_path", lambda name: "node" if node else None)
    monkeypatch.setattr(fp.subprocess, "run", version)
    monkeypatch.setattr(fp.app_paths, "get_app_data_dir", lambda: tmp_path)
    calls = []
    monkeypatch.setattr(fp, "install_package", lambda *a: calls.append("install") or {"dir": str(tmp_path)})
    monkeypatch.setattr(fp, "router_get", lambda *a: {"keys": [{"key": "synthetic", "isActive": True}]})
    monkeypatch.setattr(fp, "router_flags", lambda *a: {})
    monkeypatch.setattr(fp, "_sample", lambda *a: calls.append("sample") or fp.SampleResult())
    job = fp.Job("test", fp.Target("m", "m", "", "responses"), 2, .75, "", None,
                 fp.settings(), mode=mode, api_key="synthetic")
    fp.run_job(job)
    assert not calls
    assert job.state == "failed" and "node" in job.error.lower()
    assert job.requests == 0 and not job.api_key and job.finished is not None


def test_scorer_accepts_node_22_on_path(monkeypatch):
    def version(command, **kwargs):
        assert command == ["node-test", "--version"]
        return fp.subprocess.CompletedProcess(command, 0, stdout=b"v22.12.0\r\n")

    monkeypatch.setattr(fp.app_paths, "which_on_path", lambda name: "node-test" if name == "node" else None)
    monkeypatch.setattr(fp.subprocess, "run", version)
    fp._check_scorer()
