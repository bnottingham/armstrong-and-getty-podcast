import base64
import copy
import json
import os
import subprocess
import tempfile
import unittest

import appstore_submit
import play_promote
from store_api import ApiError, ReleaseError, sign_jwt

NOTES = [{"language": "en-US", "text": "New things."}]


class FakePlay:
    def __init__(self, internal, production, commit_error=None):
        self.tracks = {"internal": {"releases": internal}, "production": {"releases": production}}
        self.commit_error = commit_error
        self.calls = []

    def call(self, method, path, params=None, body=None):
        self.calls.append((method, path, params, body))
        if path == "/edits":
            return {"id": "E"}
        if path.endswith(":commit") and self.commit_error:
            raise ApiError(method, path, 400, self.commit_error)
        if method == "GET":
            return copy.deepcopy(self.tracks[path.rsplit("/", 1)[1]])
        return {}

    def did(self, method, path):
        return [c for c in self.calls if c[:2] == (method, path)]


def play(internal_code="10", live="9", **kwargs):
    return FakePlay([{"name": "2.0.6", "versionCodes": [internal_code], "status": "completed", "releaseNotes": NOTES}],
                    [{"name": "2.0.5", "versionCodes": [live], "status": "completed"}], **kwargs)


class PlayTest(unittest.TestCase):
    def test_check_validates_then_discards(self):
        api = play()
        self.assertIn("CHECK ONLY", play_promote.promote(api, "10", False, "check"))
        self.assertTrue(api.did("POST", "/edits/E:validate"))
        self.assertFalse(api.did("POST", "/edits/E:commit"))
        self.assertTrue(api.did("DELETE", "/edits/E"))

    def test_release_commits_the_same_build_and_notes(self):
        api = play()
        play_promote.promote(api, "10", True, "release")
        self.assertEqual(api.did("PUT", "/edits/E/tracks/production")[0][3]["releases"], [
            {"name": "2.0.6", "versionCodes": ["10"], "status": "completed", "releaseNotes": NOTES}])
        self.assertEqual(api.did("POST", "/edits/E:commit")[0][2], {"changesInReviewBehavior": "ERROR_IF_IN_REVIEW"})
        self.assertFalse(api.did("DELETE", "/edits/E"))

    def test_untested_release_never_reaches_google(self):
        api = play()
        with self.assertRaisesRegex(ReleaseError, "real phone"):
            play_promote.promote(api, "10", False, "release")
        self.assertEqual(api.calls, [])

    def refuses(self, api, code, reason):
        with self.assertRaisesRegex(ReleaseError, reason):
            play_promote.promote(api, code, True, "release")
        self.assertFalse(api.did("PUT", "/edits/E/tracks/production"))
        self.assertTrue(api.did("DELETE", "/edits/E"))

    def test_refusals(self):
        self.refuses(play(), "11", "not a finished release")
        self.refuses(play(live="10"), "10", "already has version code 10")
        self.refuses(play(live="12"), "10", "already has version code 12")
        api = play()
        api.tracks["production"]["releases"].append({"name": "x", "status": "draft", "versionCodes": ["9"]})
        self.refuses(api, "10", "draft release")
        api = play()
        del api.tracks["internal"]["releases"][0]["releaseNotes"]
        self.refuses(api, "10", "no release notes")

    def test_review_in_progress_is_left_alone(self):
        api = play(commit_error='{"reason": "CHANGES_ALREADY_IN_REVIEW"}')
        with self.assertRaisesRegex(ReleaseError, "still reviewing"):
            play_promote.promote(api, "10", True, "release")
        self.assertTrue(api.did("DELETE", "/edits/E"))

    def test_other_commit_errors_are_shown(self):
        with self.assertRaisesRegex(ReleaseError, "something else"):
            play_promote.promote(play(commit_error="something else"), "10", True, "release")


def ver(id_, name, state):
    return {"id": id_, "attributes": {"versionString": name, "appVersionState": state}}


class FakeApple:
    def __init__(self, versions=None, installs=2, drafts=(), items=(), locales=("en-US",), **build):
        self.versions = versions if versions is not None else [ver("v3", "1.0.3", "READY_FOR_DISTRIBUTION")]
        self.installs, self.drafts, self.items, self.locales = installs, drafts, items, locales
        self.build = {"processingState": "VALID", "expired": False, "usesNonExemptEncryption": False, **build}
        self.builds = 1
        self.writes = []

    def call(self, method, path, params=None, body=None):
        if method != "GET":
            self.writes.append((method, path, body))
            new = {"/v1/appStoreVersions": "v4", "/v1/reviewSubmissions": "s1"}.get(path, "x")
            return {"data": {"id": new, "attributes": {"state": "WAITING_FOR_REVIEW"}}}
        if path == "/v1/apps":
            return {"data": [{"id": "A"}]}
        if path == "/v1/builds":
            return {"data": [{"id": "B", "attributes": self.build}] * self.builds}
        if path == "/v1/apps/A/appStoreVersions":
            return {"data": self.versions}
        if path.endswith("/appStoreVersionLocalizations"):
            return {"data": [{"id": "L" + path.split("/")[3], "attributes": {"locale": l, "whatsNew": "Old notes."}}
                             for l in self.locales]}
        if path == "/v1/reviewSubmissions":
            return {"data": [{"id": d} for d in self.drafts]}
        if path.endswith("/items"):
            return {"data": [{"relationships": {"appStoreVersion": {"data": i and {"id": i}}}} for i in self.items]}
        if path.endswith("/betaBuildUsages"):
            if self.installs is None:
                raise ApiError(method, path, 500, "down")
            return {"data": [{"dataPoints": [{"values": {"installCount": self.installs}}]}] if self.installs else []}
        raise AssertionError(path)


def go(api, version="1.0.4", notes="New notes.", untested=False, mode="release", kind="AFTER_APPROVAL"):
    return appstore_submit.submit(api, version, "91", notes, kind, untested, mode)


class AppleTest(unittest.TestCase):
    def test_check_writes_nothing(self):
        api = FakeApple()
        self.assertIn("CHECK ONLY", go(api, mode="check"))
        self.assertEqual(api.writes, [])

    def test_release_creates_attaches_and_submits_in_order(self):
        api = FakeApple()
        self.assertIn("WAITING_FOR_REVIEW", go(api, kind="MANUAL"))
        self.assertEqual([w[:2] for w in api.writes], [
            ("POST", "/v1/appStoreVersions"),
            ("PATCH", "/v1/appStoreVersions/v4/relationships/build"),
            ("PATCH", "/v1/appStoreVersionLocalizations/Lv4"),
            ("POST", "/v1/reviewSubmissions"),
            ("POST", "/v1/reviewSubmissionItems"),
            ("PATCH", "/v1/reviewSubmissions/s1")])
        self.assertEqual(api.writes[0][2]["data"]["attributes"]["releaseType"], "MANUAL")
        self.assertEqual(api.writes[1][2]["data"]["id"], "B")
        self.assertEqual(api.writes[2][2]["data"]["attributes"], {"whatsNew": "New notes."})
        self.assertIs(api.writes[5][2]["data"]["attributes"]["submitted"], True)

    def test_retry_reuses_what_an_interrupted_run_left(self):
        api = FakeApple([ver("v3", "1.0.3", "READY_FOR_DISTRIBUTION"), ver("v4", "1.0.4", "READY_FOR_REVIEW")],
                        drafts=["s1"], items=["v4"])
        go(api)
        self.assertNotIn("POST", [w[0] for w in api.writes])
        self.assertEqual(api.writes[-1][1], "/v1/reviewSubmissions/s1")

    def refuses(self, api, reason, **kwargs):
        with self.assertRaisesRegex(ReleaseError, reason):
            go(api, **kwargs)
        self.assertEqual(api.writes, [])

    def test_untested_builds_need_the_override(self):
        self.refuses(FakeApple(installs=0), "no installs")
        self.refuses(FakeApple(installs=None), "did not report")
        api = FakeApple(installs=0)
        self.assertIn("NO installs", go(api, untested=True))
        self.assertTrue(api.writes)

    def test_refusals(self):
        live = ver("v3", "1.0.3", "READY_FOR_DISTRIBUTION")
        for state in ("WAITING_FOR_REVIEW", "IN_REVIEW", "PENDING_DEVELOPER_RELEASE", "SOME_NEW_STATE"):
            self.refuses(FakeApple([ver("v4", "1.0.4", state), live]), state)
        self.refuses(FakeApple([ver("v5", "1.0.5", "PREPARE_FOR_SUBMISSION"), live]), "unfinished version 1.0.5")
        self.refuses(FakeApple(), "already released", version="1.0.3")
        self.refuses(FakeApple([ver("v", "1.0.10", "READY_FOR_DISTRIBUTION")]), "already released", version="1.0.9")
        self.refuses(FakeApple(processingState="PROCESSING"), "finished processing")
        self.refuses(FakeApple(expired=True), "expired")
        self.refuses(FakeApple(usesNonExemptEncryption=None), "export compliance")
        self.refuses(FakeApple(), "release notes are the same", notes="Old notes.")
        self.refuses(FakeApple(), "1 to 4,000", notes="")
        self.refuses(FakeApple(locales=("en-US", "fr-FR")), "App Store language")
        self.refuses(FakeApple(drafts=["s1"], items=["other"]), "holds other items")
        self.refuses(FakeApple(drafts=["s1"], items=[None]), "holds other items")
        self.refuses(FakeApple(), "should look like", version="1.0.4; rm")
        api = FakeApple()
        api.builds = 0
        self.refuses(api, "found 0")


class SigningTest(unittest.TestCase):
    def test_es256_signature_verifies(self):
        with tempfile.TemporaryDirectory() as folder:
            key, pub, sig, msg = (os.path.join(folder, n) for n in ("key", "pub", "sig", "msg"))
            subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", key], check=True)
            subprocess.run(["openssl", "ec", "-in", key, "-pubout", "-out", pub], check=True, capture_output=True)
            with open(key, "rb") as f:
                pem = f.read()
            # Repeated because short r/s values (about 1 in 128) need padding.
            for i in range(150):
                token = sign_jwt({"alg": "ES256"}, {"n": i}, pem)
                message, _, signature = token.rpartition(".")
                raw = base64.urlsafe_b64decode(signature + "==")
                self.assertEqual(len(raw), 64)
            integers = b""
            for half in (raw[:32], raw[32:]):
                value = half.lstrip(b"\0")
                value = b"\0" + value if value[0] & 0x80 else value
                integers += bytes([2, len(value)]) + value
            with open(sig, "wb") as f:
                f.write(bytes([0x30, len(integers)]) + integers)
            with open(msg, "w") as f:
                f.write(message)
            subprocess.run(["openssl", "dgst", "-sha256", "-verify", pub, "-signature", sig, msg],
                           check=True, capture_output=True)
            self.assertEqual(json.loads(base64.urlsafe_b64decode(message.split(".")[1] + "==")), {"n": 149})


if __name__ == "__main__":
    unittest.main()
