"""TLS for Attention's own HTTPS requests (the update check, research fetches).

The packaged backend's OpenSSL looks for root certificates where the build machine's Python keeps them, which doesn't
exist on a user's Mac, so the default context would trust nothing. Fall back to macOS's own bundle in that case.
"""
from __future__ import annotations

from pathlib import Path
import ssl

MACOS_ROOTS = Path("/etc/ssl/cert.pem")


def context(fallback: Path = MACOS_ROOTS) -> ssl.SSLContext:
    result = ssl.create_default_context()
    if not result.cert_store_stats().get("x509_ca") and fallback.is_file():
        result.load_verify_locations(cafile=str(fallback))
    return result
