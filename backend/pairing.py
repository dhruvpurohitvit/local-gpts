"""
Pair a phone with the workbench by scanning a QR code.

Typing a strong password on a phone is the main reason people pick weak ones.
Instead, the signed-in laptop asks for a one-time pairing code and shows it as
a QR code. The phone scans it and is signed in as the same user.

Security properties:
* The code is random (40 bits), single use, and expires after 5 minutes.
* Only a hash of the code is kept in memory.
* The code travels in the URL *fragment* (`/#pair=CODE`). Browsers never send
  the fragment to a server, so it does not appear in access logs or get used
  up by link-preview bots. The page reads it and POSTs it to /auth/pair.
* Each paired device gets its own session, which can be revoked on its own.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import socket
import threading
import time

PAIR_TTL_SECONDS = int(os.getenv("SOVEREIGN_PAIR_TTL_SECONDS", "300"))
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I/L, easy to read aloud

_codes: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()


def _hash(code: str) -> str:
    normalised = code.replace("-", "").replace(" ", "").upper()
    return hashlib.sha256(normalised.encode()).hexdigest()


def start_pairing(username: str) -> tuple[str, int]:
    """Create a one-time code for this user. Returns (code, seconds_valid)."""
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    code = f"{raw[:4]}-{raw[4:]}"
    with _lock:
        _purge()
        _codes[_hash(code)] = (username, time.monotonic() + PAIR_TTL_SECONDS)
    return code, PAIR_TTL_SECONDS


def redeem(code: str) -> str | None:
    """Use up a code. Returns the username, or None if invalid or expired."""
    with _lock:
        _purge()
        entry = _codes.pop(_hash(code or ""), None)
    return entry[0] if entry else None


def _purge() -> None:
    now = time.monotonic()
    for key in [key for key, (_, expires) in _codes.items() if expires <= now]:
        del _codes[key]


def lan_ip() -> str | None:
    """The address other devices on the Wi-Fi can reach this laptop at."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))  # no packet is sent for UDP connect
            return probe.getsockname()[0]
    except OSError:
        return None


def public_base_url(request_base_url: str) -> str:
    """
    The URL the phone should open. Priority: SOVEREIGN_PUBLIC_URL (for example a
    Tailscale https address), then the URL the laptop is using, rewritten from
    localhost to the LAN IP so it works from another device.
    """
    configured = os.getenv("SOVEREIGN_PUBLIC_URL", "").strip().rstrip("/")
    if configured:
        return configured
    base = request_base_url.rstrip("/")
    for local in ("://localhost", "://127.0.0.1"):
        if local in base:
            ip = lan_ip()
            if ip:
                base = base.replace(local, f"://{ip}")
    return base


def qr_svg(text: str) -> str | None:
    try:
        import io

        import segno

        buffer = io.BytesIO()
        segno.make(text, error="m").save(buffer, kind="svg", scale=6, border=2, xmldecl=False, svgns=True)
        return buffer.getvalue().decode("utf-8")
    except ImportError:
        return None
