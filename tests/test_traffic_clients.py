import ctypes
import socket
import struct
from types import SimpleNamespace


def test_connected_apps(monkeypatch):
    import traffic_clients as clients

    local = socket.inet_aton("127.0.0.1")
    remote = socket.inet_aton("192.0.2.1")
    v6 = socket.inet_pton(socket.AF_INET6, "::1")
    port = socket.htons(20128)
    rows = {
        socket.AF_INET: [
            struct.pack("<I4sI4sII", state, src, 0, dst, dest, pid)
            for pid, state, src, dst, dest in [
                (1, 5, local, local, port), (2, 5, local, local, port),
                (3, 5, local, local, port), (4, 5, local, remote, port),
                (5, 5, remote, local, port), (6, 5, local, local, 0),
                (7, 8, local, local, port),
            ]
        ],
        socket.AF_INET6: [struct.pack("<16sII16sIIII", v6, 0, 0, v6, 0, port, 5, 8)],
    }

    def table(buf, size, order, family, kind, reserved):
        assert kind == 4
        raw = struct.pack("<I", len(rows[family])) + b"".join(rows[family])
        size._obj.value = len(raw)
        if buf is None:
            return 122
        buf.raw = raw
        return 0

    names = {1: "ZCode.exe", 2: "zcode.exe", 3: "node.exe", 8: "ChatGPT.exe"}
    monkeypatch.setattr(clients, "sys", SimpleNamespace(platform="win32"))
    api = SimpleNamespace(GetExtendedTcpTable=table)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(iphlpapi=api), raising=False)
    monkeypatch.setattr(clients.updater, "_get_process_name", names.__getitem__)
    assert clients.connected_apps(20128) == ["ChatGPT", "ZCode"]
    clients.sys.platform = "linux"
    assert clients.connected_apps(20128) == []
