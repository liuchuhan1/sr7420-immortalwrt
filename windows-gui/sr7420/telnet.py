"""Bounded root-login verifier; no command runner, transcript files or retry loop."""
from contextlib import closing
import re
import socket
import time

from .common import lan_host, require

PROMPT = r"(?:^|[\r\n])/ # ?(?:\r?\n)?$"
LOGIN_PROMPT = r"(?:login|username)\s*:"
RESTORE_WAIT_SECONDS = 120


class Telnet:
    def __init__(self, host, port=23, *, connect_timeout=5):
        self.sock = socket.create_connection((lan_host(host), port), connect_timeout)
        self.sock.settimeout(0.25)
        self.pending = b""

    def close(self):
        self.sock.close()

    def receive(self, pattern, seconds=6, on_data=None, *, response_limit=65536):
        end = time.monotonic() + seconds
        text = ""
        while time.monotonic() < end:
            try:
                incoming = self.sock.recv(8192)
            except socket.timeout:
                continue
            if not incoming:
                raise ConnectionError("Telnet connection closed before the expected response")
            self.pending += incoming
            data, index = bytearray(), 0
            while index < len(self.pending):
                if self.pending[index] != 255:
                    data.append(self.pending[index])
                    index += 1
                    continue
                if index + 1 >= len(self.pending):
                    break
                command = self.pending[index + 1]
                if command == 255:
                    data.append(255)
                    index += 2
                elif command in (251, 252, 253, 254):
                    if index + 2 >= len(self.pending):
                        break
                    option = self.pending[index + 2]
                    if command == 251:
                        self.sock.sendall(bytes([255, 254, option]))
                    elif command == 253:
                        self.sock.sendall(bytes([255, 252, option]))
                    index += 3
                elif command == 250:
                    finish = self.pending.find(bytes([255, 240]), index + 2)
                    if finish < 0:
                        break
                    index = finish + 2
                else:
                    index += 2
            self.pending = self.pending[index:]
            decoded = data.decode("utf-8", "replace")
            require(len(self.pending) < 65536 and len(text) + len(decoded) <= response_limit,
                    "Unexpected Telnet response size")
            text += decoded
            if decoded and on_data is not None:
                on_data(decoded)
            if re.search(pattern, text, re.I):
                return text
        raise TimeoutError("Expected Telnet prompt not received")

    def send(self, value):
        require("\n" not in value and "\r" not in value, "Invalid Telnet input")
        self.sock.sendall(value.encode() + b"\r\n")

    def login(self, username, password, *, seconds=6):
        self.receive(LOGIN_PROMPT, seconds=seconds)
        self._finish_login(username, password, seconds=seconds)

    def _finish_login(self, username, password, *, seconds):
        self.send(username)
        self.receive(r"password\s*:", seconds=seconds)
        self.send(password)
        self.receive(PROMPT, seconds=seconds)

    def verify(self, username, password, *, seconds=6):
        self.login(username, password, seconds=seconds)
        return self._verify_identity(seconds=seconds)

    def _verify_identity(self, *, seconds):
        self.send("id")
        identity = self.receive(PROMPT, seconds=seconds)
        require(re.search(r"\buid=0(?:\D|$)", identity) is not None, "Login is not a verified root shell")
        self.send("uname -n")
        host = self.receive(PROMPT, seconds=seconds)
        require(re.search(r"(?:^|[\r\n])SR7420(?:[\r\n]|$)", host) is not None,
                "Unexpected hostname: verify the device manually")
        return {"root_verified": True, "hostname": "SR7420", "transport": "LAN Telnet"}


def wait_for_telnet(host, password, *, seconds=RESTORE_WAIT_SECONDS, progress=None):
    """Check availability during recovery and verify the new credentials once."""
    host = lan_host(host)
    start = time.monotonic()
    deadline = start + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        if progress:
            progress(int(time.monotonic() - start))
        try:
            with closing(Telnet(host, connect_timeout=min(1.0, remaining))) as session:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                session.receive(LOGIN_PROMPT, seconds=min(2.0, remaining))
                try:
                    session._finish_login("root", password, seconds=2)
                    session._verify_identity(seconds=2)
                except (OSError, ValueError):
                    # Credentials are submitted only once, after a valid login prompt.
                    return "login-unverified"
                return "verified"
        except OSError:
            time.sleep(max(0, min(1.0, deadline - time.monotonic())))
        except ValueError:
            return "login-unverified"
    return "not-reachable"
