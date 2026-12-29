"""Loopback TCP peers identify connected executables, never individual requests."""
import ctypes
import socket
import struct
import sys

import updater

_APPS = {"chatgpt.exe": "ChatGPT", "zcode.exe": "ZCode", "claude.exe": "Claude",
         "codex.exe": "Codex"}


def connected_apps(port: int) -> list[str]:
    if sys.platform != "win32" or not 1 <= port <= 65535:
        return []
    pids = set()
    table = ctypes.windll.iphlpapi.GetExtendedTcpTable
    # Windows SDK tcpmib.h: MIB_TCPROW_OWNER_PID and MIB_TCP6ROW_OWNER_PID.
    for family, address, row in (
        (socket.AF_INET, "127.0.0.1", struct.Struct("<I4s4x4sII")),
        (socket.AF_INET6, "::1", struct.Struct("<16s8x16s4xIII")),
    ):
        local = socket.inet_pton(family, address)
        size = ctypes.c_uint32()
        # TCP_TABLE_OWNER_PID_CONNECTIONS = 4, ERROR_INSUFFICIENT_BUFFER = 122.
        if table(None, ctypes.byref(size), False, family, 4, 0) != 122:
            continue
        buf = ctypes.create_string_buffer(size.value)
        if table(buf, ctypes.byref(size), False, family, 4, 0):
            continue
        count, = struct.unpack_from("<I", buf)
        for i in range(count):
            values = row.unpack_from(buf, 4 + i * row.size)
            if family == socket.AF_INET:
                state, src, dst, dest, pid = values
            else:
                src, dst, dest, state, pid = values
            if state == 5 and src == dst == local and dest & 0xffff == socket.htons(port) and pid:
                pids.add(pid)
    return sorted({name for pid in pids if (name := _APPS.get(updater._get_process_name(pid).lower()))})
