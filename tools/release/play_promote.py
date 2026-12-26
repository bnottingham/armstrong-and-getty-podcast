"""Promote a build that is already on Play's internal track to production (100%).

Env: PLAY_JSON_B64, VERSION_CODE, TESTED ("true"/"false"), MODE ("check"/"release").
"check" does everything except commit: Google validates the change, then it is discarded.
"""
import base64
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from store_api import Api, ApiError, ReleaseError, run, sign_jwt

PACKAGE = "com.nomnomsom.armstrongandgetty"
TOKEN_URL = "https://oauth2.googleapis.com/token"


def access_token(account):
    now = int(time.time())
    assertion = sign_jwt({"alg": "RS256", "typ": "JWT"}, {
        "iss": account["client_email"], "aud": TOKEN_URL, "iat": now, "exp": now + 600,
        "scope": "https://www.googleapis.com/auth/androidpublisher",
    }, account["private_key"].encode())
    data = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}).encode()
    with urllib.request.urlopen(TOKEN_URL, data=data, timeout=60) as response:
        return json.load(response)["access_token"]


def plan(internal, production, code):
    """The release to put on production, or a ReleaseError saying why not."""
    source = next((r for r in internal.get("releases", [])
                   if code in r.get("versionCodes", []) and r.get("status") == "completed"), None)
    if source is None:
        raise ReleaseError(f"version code {code} is not a finished release on the internal track.")
    if source["versionCodes"] != [code]:
        raise ReleaseError(f"the internal release holds several builds {source['versionCodes']}; use Play Console.")
    if not source.get("releaseNotes"):
        raise ReleaseError("the internal release has no release notes.")
    for release in production.get("releases", []):
        if release.get("status") != "completed":
            raise ReleaseError(f"production already has a {release.get('status')} release "
                               f"({release.get('name')}); finish or discard it in Play Console first.")
        if any(int(live) >= int(code) for live in release.get("versionCodes", [])):
            raise ReleaseError(f"production already has version code {max(release['versionCodes'], key=int)}.")
    return {"name": source.get("name") or code, "versionCodes": [code], "status": "completed",
            "releaseNotes": source["releaseNotes"]}


def promote(api, code, tested, mode):
    if mode not in ("check", "release"):
        raise ReleaseError(f"unknown mode {mode!r}.")
    if not code.isdigit():
        raise ReleaseError(f"version code must be a number, not {code!r}.")
    if mode == "release" and not tested:
        raise ReleaseError("tick \"tested on a phone\" once this exact version has run on a real phone. "
                           "Google does not let this workflow check that itself.")
    edit = api.call("POST", "/edits", body={})["id"]
    committed = False
    try:
        release = plan(api.call("GET", f"/edits/{edit}/tracks/internal"),
                       api.call("GET", f"/edits/{edit}/tracks/production"), code)
        api.call("PUT", f"/edits/{edit}/tracks/production",
                 body={"track": "production", "releases": [release]})
        api.call("POST", f"/edits/{edit}:validate", body={})
        label = f"Android {release['name']} ({code})"
        notes = "\n".join(note["text"] for note in release["releaseNotes"])
        if mode == "check":
            return (f"CHECK ONLY: {label} can be promoted to production. Nothing was changed.\n\n"
                    f"Not checked: whether anyone has installed it, or whether another change is in review.\n\n"
                    f"Release notes:\n{notes}")
        try:
            # Google's default would silently cancel whatever is already in review.
            api.call("POST", f"/edits/{edit}:commit",
                     params={"changesInReviewBehavior": "ERROR_IF_IN_REVIEW"}, body={})
        except ApiError as error:
            if "CHANGES_ALREADY_IN_REVIEW" in error.body:
                raise ReleaseError("Google is still reviewing an earlier change; wait for it to finish.") from None
            raise
        committed = True
        return (f"{label} was sent to production for all listeners. "
                f"It goes live after Google's review.\n\nRelease notes:\n{notes}")
    finally:
        if not committed:
            try:
                api.call("DELETE", f"/edits/{edit}")
            except ReleaseError as error:
                print(f"Could not discard the unused Play edit (it expires by itself): {error}")


def main():
    account = json.loads(base64.b64decode(os.environ["PLAY_JSON_B64"]))
    api = Api(f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{PACKAGE}",
              access_token(account))
    return promote(api, os.environ["VERSION_CODE"].strip(), os.environ["TESTED"] == "true", os.environ["MODE"])


if __name__ == "__main__":
    sys.exit(run(main))
