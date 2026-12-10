"""HTTPS requests to the internet (pronunciation, recommended dictionaries), with certificates checked by the
system (truststore), as a browser would.

Python's own check is not enough here: the Python inside the Mac app has no certificates at all, and on Windows it
only knows those already used on this PC and can follow an old cross-signed one to a dead end (github.com refused:
"unable to get issuer certificate")."""
from __future__ import annotations

import ssl
import urllib.request

import truststore


def ssl_context() -> ssl.SSLContext:
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def urlopen(request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout, context=ssl_context())
