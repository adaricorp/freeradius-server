#!/usr/bin/env python3
"""Does an image keep the limits that patches 0004 and 0006 set for TLS messages?

Usage: tls-limits.py <image>     (needs docker, and only Python's own library)

Starts the image with its stock configuration and sends it TLS messages by EAP-TLS,
as a device without any credentials would. radiusd has to refuse what is past a limit
before OpenSSL works on it, and say why in its log. It has to let OpenSSL read what is
within the limits.
"""

import hashlib
import hmac
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import time

SECRET = b"testing123"
EAP_TLS = 13


# ---- certificates: only as much of one as OpenSSL needs to get to the key ----


def der(tag: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    size = len(body)
    if size < 128:
        return bytes([tag, size]) + body
    return bytes([tag, 0x82]) + size.to_bytes(2, "big") + body


def sequence(*parts: bytes) -> bytes:
    return der(0x30, *parts)


def integer(n: int) -> bytes:
    return der(0x02, n.to_bytes(n.bit_length() // 8 + 1, "big"))


def oid(hexadecimal: str) -> bytes:
    return der(0x06, bytes.fromhex(hexadecimal))


def certificate(curve: bytes) -> bytes:
    """One whose key is the generator of P-256, on ``curve``."""
    algorithm = sequence(oid("2a8648ce3d040302"))  # ecdsa-with-SHA256
    key = sequence(sequence(oid("2a8648ce3d0201"), curve), der(0x03, b"\0", POINT))
    valid = sequence(der(0x17, b"260101000000Z"), der(0x17, b"360101000000Z"))
    body = sequence(integer(1), algorithm, sequence(), valid, sequence(), key)
    return sequence(body, algorithm, der(0x03, b"\0"))


# P-256 (FIPS 186-4, D.1.2.3), written out in full and by its name
PRIME = 2**256 - 2**224 + 2**192 + 2**96 - 1
B = "5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b"
ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
POINT = bytes.fromhex(
    "046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296"
    "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5"
)
FULL = certificate(
    sequence(
        integer(1),
        sequence(oid("2a8648ce3d0101"), integer(PRIME)),
        sequence(
            der(0x04, (PRIME - 3).to_bytes(32, "big")), der(0x04, bytes.fromhex(B))
        ),
        der(0x04, POINT),
        integer(ORDER),
    )
)
NAMED = certificate(oid("2a8648ce3d030107"))


# ---- TLS 1.2 messages ----


def sized(data: bytes, octets: int = 2) -> bytes:
    return len(data).to_bytes(octets, "big") + data


def numbers(*values: int) -> bytes:
    return b"".join(value.to_bytes(2, "big") for value in values)


def message(kind: int, body: bytes, record: int = 16000) -> bytes:
    """A handshake message, cut into TLS records of ``record`` bytes."""
    whole = bytes([kind]) + sized(body, 3)
    cut = [whole[at : at + record] for at in range(0, len(whole), record)]
    return b"".join(b"\x16\3\3" + sized(part) for part in cut)


def certificates(*listed: bytes, record: int = 16000) -> bytes:
    return message(11, sized(b"".join(sized(c, 3) for c in listed), 3), record)


def client_hello(
    ciphers: int = 0,
    groups: int = 0,
    algorithms: int = 0,
    responders: int = 0,
    requested: int = 0,
    names: int = 0,
) -> bytes:
    """An ordinary one, with lists filled up to so many entries."""

    def filled(values: tuple[int, ...], size: int) -> bytes:
        return sized(numbers(*values, *[0xFEFE] * (size - len(values))))

    extensions = [
        (10, filled((23,), groups)),
        (11, b"\1\0"),  # points which aren't compressed
        (13, filled((0x0804, 0x0401, 0x0403), algorithms)),
    ]
    # As short as they can be: an OCSP responder has 6 octets, an OCSP extension 7
    # (and all of them together 2 to 4 more), and a CA name 4
    if responders or requested:
        listed = sized(der(0xA1, sequence())) * responders
        asked = sequence(sequence(oid("2a"), der(0x04)) * requested)
        extensions.append((5, b"\1" + sized(listed) + sized(asked)))
    if names:
        extensions.append((47, sized(sized(sequence()) * names)))
    return message(
        1,
        b"\3\3"
        + os.urandom(32)
        + b"\0"
        + filled((0xC02F, 0xC030), ciphers)
        + b"\1\0"
        + sized(b"".join(numbers(kind) + sized(data) for kind, data in extensions)),
    )


# ---- a device, and the access point that passes its messages on ----


class Device:
    def __init__(self, port: int) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.connect(("127.0.0.1", port))
        self.socket.settimeout(60)
        self.number = 0
        self.state = b""
        self.eap = b""
        self.code = 0

    def send(self, kind: int, data: bytes) -> None:
        """One EAP response, and the answer to it."""
        number = self.eap[1] if self.eap else 0
        eap = bytes([2, number]) + (5 + len(data)).to_bytes(2, "big") + bytes([kind])
        eap += data
        cut = [eap[at : at + 253] for at in range(0, len(eap), 253)]
        attributes = [(1, b"somebody"), *((79, part) for part in cut)]
        if self.state:
            attributes.append((24, self.state))
        attributes.append((80, bytes(16)))  # Message-Authenticator, the last one
        body = b"".join(bytes([t, len(v) + 2]) + v for t, v in attributes)
        self.number = (self.number + 1) % 256
        head = bytes([1, self.number]) + (20 + len(body)).to_bytes(2, "big")
        packet = head + os.urandom(16) + body
        signed = hmac.new(SECRET, packet, hashlib.md5).digest()
        self.socket.send(packet[:-16] + signed)
        answer = self.socket.recv(4096)
        self.code, self.state, self.eap, at = answer[0], b"", b"", 20
        while at < len(answer):
            kind, size = answer[at], answer[at + 1]
            if kind == 24:
                self.state = answer[at + 2 : at + size]
            elif kind == 79:
                self.eap += answer[at + 2 : at + size]
            at += size

    def send_tls(self, data: bytes, piece: int) -> None:
        """``data`` in EAP messages of ``piece`` bytes, and all of the answer."""
        for at in range(0, len(data), piece):
            more = 0x40 if at + piece < len(data) else 0
            flags = bytes([more])
            if at == 0:
                flags = bytes([0x80 | more]) + len(data).to_bytes(4, "big")
            self.send(EAP_TLS, flags + data[at : at + piece])
        while self.code == 11 and self.eap[5] & 0x40:
            self.send(EAP_TLS, b"\0")

    def sign_in(self, hello: bytes, then: bytes, piece: int) -> None:
        """Begin EAP-TLS with ``hello``, and answer with ``then``, if there is any."""
        self.send(1, b"somebody")
        if self.eap[4] != EAP_TLS:
            self.send(3, bytes([EAP_TLS]))
        self.send_tls(hello, piece)
        if then:
            self.send_tls(then, piece)
        # An alert is the only message of 7 bytes, and a device acknowledges it
        if self.code == 11 and self.eap[10:11] == b"\x15":
            self.send(EAP_TLS, b"\0")


# ---- the cases ----

CURVE = "one has an elliptic curve which is written out in full"
NUMBER = "there are more than 10"
READ = "OpenSSL says error"
OFFERS = "it offers more than 500 "
CIPHERS, GROUPS = OFFERS + "ciphers", OFFERS + "groups"
ALGORITHMS = OFFERS + "signature algorithms"
OCSP = "it offers more than 1024 octets of OCSP responders and extensions"
NAMES = "it offers more than 1024 octets of CA names"
REASONS = (CURVE, NUMBER, READ, CIPHERS, GROUPS, ALGORITHMS, OCSP, NAMES)
HELLO = client_hello()
REFUSED, GOES_ON = 3, 11
CASES = [
    ("a curve written out in full", HELLO, certificates(FULL), 1000, CURVE),
    ("the same, in small pieces", HELLO, certificates(FULL, record=100), 130, CURVE),
    ("the same, behind 9 others", HELLO, certificates(*[NAMED] * 9, FULL), 1000, CURVE),
    ("11 certificates", HELLO, certificates(*[NAMED] * 11), 1000, NUMBER),
    ("10 certificates", HELLO, certificates(*[NAMED] * 10), 1000, READ),
    ("501 ciphers", client_hello(ciphers=501), b"", 1000, CIPHERS),
    ("501 groups", client_hello(groups=501), b"", 1000, GROUPS),
    ("501 algorithms", client_hello(algorithms=501), b"", 1000, ALGORITHMS),
    ("500 of each", client_hello(500, 500, 500), b"", 1000, None),
    ("171 OCSP responders", client_hello(responders=171), b"", 1000, OCSP),
    ("146 OCSP extensions", client_hello(requested=146), b"", 1000, OCSP),
    ("257 CA names", client_hello(names=257), b"", 1000, NAMES),
    ("1024 octets of each", client_hello(0, 0, 0, 168, 2, 256), b"", 1000, None),
]


def docker(*arguments: str) -> str:
    done = subprocess.run(
        ["docker", *arguments],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    return done.stdout


def main() -> int:
    wrong = 0
    with tempfile.TemporaryDirectory() as folder:
        clients = pathlib.Path(folder, "clients.conf")
        clients.write_text(
            f"client any {{\n ipaddr = 0.0.0.0/0\n secret = {SECRET.decode()}\n}}\n"
        )
        clients.chmod(0o644)
        pathlib.Path(folder).chmod(0o755)
        name = docker(
            *("run", "-d", "-p", "127.0.0.1::1812/udp"),
            *("-v", f"{clients}:/etc/freeradius/clients.conf:ro"),
            *(sys.argv[1], "freeradius", "-l", "stdout"),
        ).strip()
        try:
            for _ in range(120):
                if "Ready to process requests" in docker("logs", name):
                    break
                time.sleep(0.5)
            else:
                sys.exit("radiusd did not start:\n" + docker("logs", name))
            port = int(docker("port", name, "1812/udp").split(":")[-1])
            for title, hello, then, piece, expected in CASES:
                seen = len(docker("logs", name))
                device = Device(port)
                device.sign_in(hello, then, piece)
                time.sleep(0.2)
                log = docker("logs", name)[seen:]
                reasons = [reason for reason in REASONS if reason in log]
                good = device.code == (REFUSED if expected else GOES_ON)
                good = good and reasons == ([expected] if expected else [])
                wrong += not good
                answer = {2: "accepted", REFUSED: "refused", GOES_ON: "goes on"}
                print(
                    f"{'ok   ' if good else 'WRONG'} {title}:"
                    f" {answer.get(device.code, device.code)}; the log says {reasons}"
                )
                if not good:
                    print(re.sub(r"(?m)^", "      ", log[-1500:]))
        finally:
            docker("rm", "-f", name)
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
