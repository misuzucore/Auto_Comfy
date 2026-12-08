"""极简 WebSocket 客户端（只用标准库，够用就行）。

ComfyUI 的 /ws 会推送 JSON 文本帧（progress / executing / executed…），
这里只做：握手、读文本帧、回 pong、断线重连交给上层。
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import threading
import time
from urllib.parse import urlparse


class WSClient(threading.Thread):
    def __init__(self, url: str, on_message, on_state=None) -> None:
        super().__init__(daemon=True)
        self.url = url
        self.on_message = on_message
        self.on_state = on_state or (lambda *_: None)
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._buf = bytearray()

    # -- 对外 ----------------------------------------------------------
    def close(self) -> None:
        self._stop.set()
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass

    # -- 线程主体 ------------------------------------------------------
    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self._connect()
                self.on_state("open")
                self._read_loop()
            except Exception as exc:  # noqa: BLE001
                self.on_state("error", str(exc))
            finally:
                try:
                    if self._sock:
                        self._sock.close()
                except OSError:
                    pass
                self._sock = None
            if self._stop.is_set():
                break
            time.sleep(2.0)   # 断了就等 2 秒重连

    # -- 内部 ----------------------------------------------------------
    def _connect(self) -> None:
        u = urlparse(self.url)
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "wss" else 80)
        path = (u.path or "/ws") + (("?" + u.query) if u.query else "")
        sock = socket.create_connection((host, port), timeout=8)
        sock.settimeout(None)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        sock.sendall(req.encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket 握手失败：连接被关闭")
            head += chunk
            if len(head) > 65536:
                raise ConnectionError("WebSocket 握手失败：响应过长")
        head, _, rest = head.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0]
        if b"101" not in status:
            raise ConnectionError(f"WebSocket 握手失败：{status.decode('latin1')}")
        self._buf = bytearray(rest)
        self._sock = sock

    def _recv_exact(self, n: int) -> bytes | None:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                return None
            self._buf += chunk
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read_loop(self) -> None:
        buf_text = bytearray()
        while not self._stop.is_set():
            hdr = self._recv_exact(2)
            if hdr is None:
                return
            b1, b2 = hdr[0], hdr[1]
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            payload = self._recv_exact(length) if length else b""
            if payload is None:
                return
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:          # close
                return
            if opcode == 0x9:          # ping -> pong
                self._send(payload, 0xA)
                continue
            if opcode == 0xA:          # pong
                continue
            if opcode in (0x1, 0x2, 0x0):
                if opcode != 0x2:
                    buf_text += payload
                if fin:
                    if opcode == 0x1 or buf_text:
                        try:
                            self.on_message(json.loads(bytes(buf_text).decode("utf-8", "ignore")))
                        except Exception:  # noqa: BLE001
                            pass
                    buf_text.clear()

    def _send(self, payload: bytes, opcode: int) -> None:
        sock = self._sock
        if not sock:
            return
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        try:
            sock.sendall(head + mask + masked)
        except OSError:
            pass
