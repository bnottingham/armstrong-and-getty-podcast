"""Submit a build that is already in TestFlight to App Store review.

Env: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_P8_BASE64, VERSION, BUILD, RELEASE_TYPE
("AFTER_APPROVAL"/"MANUAL"), ALLOW_UNTESTED ("true"/"false"), MODE ("check"/"release"),
NOTES_FILE. "check" only reads.
"""
import base64
import os
import re
import sys
import time

from store_api import Api, ApiError, ReleaseError, run, sign_jwt

BUNDLE_ID = "nomnomsom.armstrongandgetty"
LOCALE = "en-US"
EDITABLE = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED",
            "INVALID_BINARY", "READY_FOR_REVIEW"}
FINISHED = {"READY_FOR_DISTRIBUTION", "REPLACED_WITH_NEW_VERSION"}


def only(items, what):
    if len(items) != 1:
        raise ReleaseError(f"expected exactly one {what}, found {len(items)}.")
    return items[0]


def number(version):
    return tuple(int(part) for part in version.split("."))


def installs(api, build_id):
    """TestFlight installs, or None when Apple does not say."""
    try:
        data = api.call("GET", f"/v1/builds/{build_id}/metrics/betaBuildUsages").get("data", [])
        return sum(point.get("values", {}).get("installCount", 0)
                   for entry in data for point in entry.get("dataPoints", []))
    except ApiError as error:
        print(f"Could not read TestFlight installs: {error}")
        return None


def find_build(api, app_id, version, build):
    found = api.call("GET", "/v1/builds", params={
        "filter[app]": app_id, "filter[version]": build, "filter[preReleaseVersion.version]": version})["data"]
    match = only(found, f"build {build} of version {version} in TestFlight")
    state = match["attributes"]
    if state.get("processingState") != "VALID":
        raise ReleaseError(f"Apple has not finished processing the build ({state.get('processingState')}).")
    if state.get("expired"):
        raise ReleaseError("the build has expired; upload a new one.")
    if state.get("usesNonExemptEncryption") is None:
        raise ReleaseError("the build is missing its export compliance answer; give it in App Store Connect.")
    return match["id"]


def find_version(versions, version):
    """The editable version to reuse (None = create one), or a ReleaseError."""
    reuse = None
    for item in versions:
        name, state = item["attributes"]["versionString"], item["attributes"]["appVersionState"]
        if state in FINISHED:
            if number(name) >= number(version):
                raise ReleaseError(f"version {name} is already released, so {version} cannot be.")
        elif state not in EDITABLE:
            raise ReleaseError(f"version {name} is {state}; wait for it, or remove it in App Store Connect.")
        elif name != version:
            raise ReleaseError(f"an unfinished version {name} exists; finish or delete it in App Store Connect.")
        else:
            reuse = item["id"]
    return reuse


def localization(api, version_id):
    found = api.call("GET", f"/v1/appStoreVersions/{version_id}/appStoreVersionLocalizations")["data"]
    match = only(found, "App Store language")
    if match["attributes"]["locale"] != LOCALE:
        raise ReleaseError(f"the App Store language is {match['attributes']['locale']}, not {LOCALE}.")
    return match


def check_notes_are_new(api, versions, notes):
    live = next((v for v in versions if v["attributes"]["appVersionState"] == "READY_FOR_DISTRIBUTION"), None)
    if live and (localization(api, live["id"])["attributes"].get("whatsNew") or "").strip() == notes:
        raise ReleaseError(f"the release notes are the same as version {live['attributes']['versionString']}'s; "
                           "update the iOS whatsnew file.")


def open_submission(api, app_id, version_id):
    """Reuse the app's draft submission if it holds nothing else. Returns (id or None, has our version)."""
    drafts = api.call("GET", "/v1/reviewSubmissions", params={
        "filter[app]": app_id, "filter[platform]": "IOS", "filter[state]": "READY_FOR_REVIEW"})["data"]
    if not drafts:
        return None, False
    draft = only(drafts, "draft submission")["id"]
    items = api.call("GET", f"/v1/reviewSubmissions/{draft}/items", params={"include": "appStoreVersion"})["data"]
    ids = [((i.get("relationships", {}).get("appStoreVersion") or {}).get("data") or {}).get("id") for i in items]
    if any(i is None or i != version_id for i in ids):
        raise ReleaseError("a draft submission holds other items; submit or clear it in App Store Connect.")
    return draft, bool(ids)


def submit(api, version, build, notes, release_type, allow_untested, mode):
    if mode not in ("check", "release"):
        raise ReleaseError(f"unknown mode {mode!r}.")
    if release_type not in ("AFTER_APPROVAL", "MANUAL"):
        raise ReleaseError(f"unknown release type {release_type!r}.")
    if not re.fullmatch(r"\d+(\.\d+){1,2}", version) or not build.isdigit():
        raise ReleaseError(f"version {version!r} / build {build!r} should look like 1.0.4 / 91.")
    if not notes or len(notes) > 4000:
        raise ReleaseError("the release notes must be 1 to 4,000 characters.")

    app_id = only(api.call("GET", "/v1/apps", params={"filter[bundleId]": BUNDLE_ID})["data"], "app")["id"]
    build_id = find_build(api, app_id, version, build)
    versions = api.call("GET", f"/v1/apps/{app_id}/appStoreVersions",
                        params={"filter[platform]": "IOS", "limit": 200})["data"]
    version_id = find_version(versions, version)
    check_notes_are_new(api, versions, notes)
    draft, already_added = open_submission(api, app_id, version_id)
    count = installs(api, build_id)
    if not count and not allow_untested:
        seen = "Apple did not report its installs" if count is None else "TestFlight shows no installs of it"
        raise ReleaseError(f"build {build} looks untested: {seen}. Install it from TestFlight and try again "
                           "(the count can lag), or tick \"release even if untested\".")

    tested = {None: "installs unknown", 0: "NO installs"}.get(count, f"{count} installs")
    label = f"iOS {version} ({build}), TestFlight: {tested}"
    if mode == "check":
        return (f"CHECK ONLY: {label}, can be submitted. Nothing was changed.\n\n"
                f"Not checked: whether this API key is allowed to submit.\n\nRelease notes:\n{notes}")

    if version_id is None:
        version_id = api.call("POST", "/v1/appStoreVersions", body={"data": {
            "type": "appStoreVersions",
            "attributes": {"platform": "IOS", "versionString": version, "releaseType": release_type},
            "relationships": {"app": {"data": {"type": "apps", "id": app_id}}}}})["data"]["id"]
    else:
        api.call("PATCH", f"/v1/appStoreVersions/{version_id}", body={"data": {
            "type": "appStoreVersions", "id": version_id, "attributes": {"releaseType": release_type}}})
    api.call("PATCH", f"/v1/appStoreVersions/{version_id}/relationships/build",
             body={"data": {"type": "builds", "id": build_id}})
    text = localization(api, version_id)["id"]
    api.call("PATCH", f"/v1/appStoreVersionLocalizations/{text}", body={"data": {
        "type": "appStoreVersionLocalizations", "id": text, "attributes": {"whatsNew": notes}}})
    if draft is None:
        draft = api.call("POST", "/v1/reviewSubmissions", body={"data": {
            "type": "reviewSubmissions", "attributes": {"platform": "IOS"},
            "relationships": {"app": {"data": {"type": "apps", "id": app_id}}}}})["data"]["id"]
    if not already_added:
        api.call("POST", "/v1/reviewSubmissionItems", body={"data": {
            "type": "reviewSubmissionItems", "relationships": {
                "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": draft}},
                "appStoreVersion": {"data": {"type": "appStoreVersions", "id": version_id}}}}})
    state = api.call("PATCH", f"/v1/reviewSubmissions/{draft}", body={"data": {
        "type": "reviewSubmissions", "id": draft, "attributes": {"submitted": True}}})["data"]["attributes"]["state"]
    after = ("It goes live to everyone once Apple approves it." if release_type == "AFTER_APPROVAL"
             else "After approval, release it by hand in App Store Connect.")
    return f"{label}, was submitted to Apple (state: {state}). {after}\n\nRelease notes:\n{notes}"


def main():
    env = os.environ
    now = int(time.time())
    token = sign_jwt({"alg": "ES256", "kid": env["ASC_KEY_ID"], "typ": "JWT"},
                     {"iss": env["ASC_ISSUER_ID"], "iat": now, "exp": now + 900, "aud": "appstoreconnect-v1"},
                     base64.b64decode(env["ASC_KEY_P8_BASE64"]))
    with open(env["NOTES_FILE"], encoding="utf-8") as f:
        notes = f.read().strip()
    return submit(Api("https://api.appstoreconnect.apple.com", token), env["VERSION"].strip(), env["BUILD"].strip(),
                  notes, env["RELEASE_TYPE"], env["ALLOW_UNTESTED"] == "true", env["MODE"])


if __name__ == "__main__":
    sys.exit(run(main))
