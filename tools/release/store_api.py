"""Shared helpers for the store release scripts (standard library + openssl only)."""
import base64
import json
import os
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request


class ReleaseError(Exception):
    """A reason not to release, worded for the person who started the workflow."""


class ApiError(ReleaseError):
    def __init__(self, method, path, status, body):
        self.status = status
        self.body = body
        super().__init__(f"{method} {path} failed with HTTP {status}: {body[:1500]}")


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def _der_to_raw(der):
    """ECDSA P-256 signature: DER (openssl) -> 64-byte r||s (JWT)."""
    if der[0] != 0x30:
        raise ValueError("not a DER signature")
    pos, parts = 2, []
    for _ in range(2):
        if der[pos] != 0x02:
            raise ValueError("not a DER signature")
        size = der[pos + 1]
        number = der[pos + 2:pos + 2 + size].lstrip(b"\0")
        parts.append(number.rjust(32, b"\0"))
        pos += 2 + size
    return b"".join(parts)


def sign_jwt(header, claims, pem):
    """Sign with openssl. The key touches disk only as a 0600 temp file, removed at once."""
    message = b64url(json.dumps(header).encode()) + b"." + b64url(json.dumps(claims).encode())
    fd, path = tempfile.mkstemp(dir=os.environ.get("RUNNER_TEMP"))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", path], input=message,
                                   capture_output=True, check=True).stdout
    finally:
        os.remove(path)
    if header["alg"] == "ES256":
        signature = _der_to_raw(signature)
    return (message + b"." + b64url(signature)).decode()


class Api:
    def __init__(self, base, token):
        self.base = base
        self.token = token

    def call(self, method, path, params=None, body=None):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        request = urllib.request.Request(
            url, method=method, headers={"Authorization": f"Bearer {self.token}"},
            data=None if body is None else json.dumps(body).encode())
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raise ApiError(method, path, error.code, error.read().decode(errors="replace")) from None
        except urllib.error.URLError as error:
            raise ReleaseError(f"{method} {path} could not reach the store: {error.reason}") from None
        return json.loads(raw) if raw else {}


def run(main):
    """Run main(), print the outcome, and add it to the GitHub run summary."""
    try:
        message, code = main(), 0
    except ReleaseError as error:
        message, code = f"STOPPED: {error}", 1
    print(message)
    if code:
        print("::error::" + message.replace("%", "%25").replace("\n", "%0A"))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(message + "\n")
    return code
