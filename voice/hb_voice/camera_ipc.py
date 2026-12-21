"""Packets of the camera worker socket. Python 3.8, standard library only.

One packet is a 4-byte big-endian length, that many bytes of UTF-8 JSON (at most 4096), then header["jpeg_bytes"]
raw bytes. File descriptors travel with the first bytes of the packet (SCM_RIGHTS)."""
import array
import json
import os
import socket
import struct

VERSION = 1
MAX_HEADER = 4096
MAX_FDS = 4


class ProtocolError(ValueError):
    """The peer sent something this protocol does not allow. The stream can no longer be trusted."""


def send_packet(sock, header, payload=b"", fds=()):
    """Callers that share a socket between threads hold their own lock around the whole call."""
    body = json.dumps(dict(header, v=VERSION), separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_HEADER:
        raise ProtocolError("header is longer than %d bytes" % MAX_HEADER)
    data = struct.pack(">I", len(body)) + body
    if fds:
        ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
        data = data[sock.sendmsg([data], ancillary):]
    sock.sendall(data)
    if payload:
        sock.sendall(payload)


def _read(sock, size, fds, *, ancillary):
    buffer = bytearray(size)
    view, got = memoryview(buffer), 0
    while got < size:
        if ancillary:
            count, items, flags, _ = sock.recvmsg_into([view[got:]], socket.CMSG_SPACE(MAX_FDS * 4))
            if flags & socket.MSG_CTRUNC:
                raise ProtocolError("too many file descriptors")
            for level, kind, data in items:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    received = array.array("i")
                    received.frombytes(data[:len(data) - len(data) % received.itemsize])
                    fds.extend(received)
        else:
            count = sock.recv_into(view[got:])
        if count == 0:
            raise EOFError("peer closed the socket")
        got += count
    return buffer


def recv_packet(sock, max_payload=0):
    """Return (header, payload, fds). EOFError: the peer closed. ProtocolError: anything malformed.
    The caller owns the returned descriptors."""
    fds = []
    try:
        (size,) = struct.unpack(">I", _read(sock, 4, fds, ancillary=True))
        if not 0 < size <= MAX_HEADER:
            raise ProtocolError("bad header length %d" % size)
        body = bytes(_read(sock, size, fds, ancillary=True))
        try:
            header = json.loads(body.decode("utf-8"))
        except ValueError:
            raise ProtocolError("header is not UTF-8 JSON")
        if not isinstance(header, dict) or header.get("v") != VERSION or not isinstance(header.get("op"), str):
            raise ProtocolError("header has no valid v and op")
        length = header.get("jpeg_bytes", 0)
        if type(length) is not int or not 0 <= length <= max_payload:
            raise ProtocolError("bad payload length")
        payload = bytes(_read(sock, length, fds, ancillary=False)) if length else b""
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise
    return header, payload, fds
