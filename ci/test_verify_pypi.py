"""Offline unit tests for the local-only release verifier."""

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

_spec = importlib.util.spec_from_file_location("verify_pypi", Path(__file__).with_name("verify_pypi.py"))
verifier = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verifier)


VERSION = "0.3.1"
NAMES = (f"cgroupspy-{VERSION}-py2.py3-none-any.whl", f"cgroupspy-{VERSION}.tar.gz", "SHA256SUMS")
BYTES = {name: ("payload:" + name).encode() for name in NAMES}


def manifest():
    pins = {
        name: {"id": i, "size": len(BYTES[name]), "sha256": hashlib.sha256(BYTES[name]).hexdigest()}
        for i, name in enumerate(NAMES, 1)
    }
    sums = "".join(
        f"{pins[name]['sha256']}  {name}\n" for name in sorted(NAMES) if name != "SHA256SUMS"
    ).encode("ascii")
    pins["SHA256SUMS"].update(size=len(sums), sha256=hashlib.sha256(sums).hexdigest())
    return {
        "schema": 1,
        "version": VERSION,
        "commit": "a" * 40,
        "tag_object": "b" * 40,
        "release_id": 101,
        "ci_run_id": 202,
        "assets": pins,
    }


class ManifestTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(verifier.validate(manifest())["version"], VERSION)

    def test_rejects_unsigned_historical_version(self):
        value = manifest()
        value["version"] = "0.3.0"
        with self.assertRaises(verifier.Refusal):
            verifier.validate(value)

    def test_rejects_bad_sha_and_extra_file(self):
        value = manifest()
        value["assets"][NAMES[0]]["sha256"] = "0" * 63
        with self.assertRaises(verifier.Refusal):
            verifier.validate(value)
        value = manifest()
        value["assets"]["extra.whl"] = value["assets"][NAMES[0]]
        with self.assertRaises(verifier.Refusal):
            verifier.validate(value)

    def test_rejects_duplicate_json_key(self):
        with self.assertRaises(verifier.Refusal):
            json.loads('{"x":1,"x":2}', object_pairs_hook=verifier.pairs)


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "GITHUB_REPOSITORY": verifier.REPO,
            "GITHUB_REPOSITORY_ID": str(verifier.REPO_ID),
            "GITHUB_REPOSITORY_OWNER_ID": str(verifier.ORG_ID),
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF": "refs/heads/master",
            "GITHUB_REF_PROTECTED": "true",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_ACTOR": verifier.ACTION_ACTOR,
            "GITHUB_TRIGGERING_ACTOR": verifier.ACTION_ACTOR,
            "GITHUB_ACTOR_ID": str(verifier.ACTION_ACTOR_ID),
            "GITHUB_WORKFLOW_REF": verifier.REPO + "/" + verifier.WORKFLOW + "@refs/heads/master",
            "GITHUB_WORKFLOW_SHA": "c" * 40,
            "GITHUB_SHA": "c" * 40,
        }
        self.patch = patch.dict("os.environ", self.env, clear=True)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_rejects_wrong_actor_and_rerun(self):
        with patch.dict("os.environ", {"GITHUB_ACTOR": "other"}):
            with self.assertRaises(verifier.Refusal):
                verifier.verify(manifest())
        with patch.dict("os.environ", {"GITHUB_RUN_ATTEMPT": "2"}):
            with self.assertRaises(verifier.Refusal):
                verifier.verify(manifest())

    def test_rejects_wrong_sha_before_network(self):
        value = manifest()
        value["ci_run_id"] = 202
        # All online evidence routes are disabled: a bad context must refuse first.
        with patch.object(verifier, "github_verify", side_effect=AssertionError("network phase reached")):
            with self.assertRaises(verifier.Refusal):
                verifier.verify(value)


class PyPITests(unittest.TestCase):
    def test_partial_inventory_refuses(self):
        version_doc = {"info": {"name": "cgroupspy", "version": VERSION}, "urls": []}
        simple = {"name": "cgroupspy", "files": []}
        project = {"info": {"name": "cgroupspy"}, "releases": {}}

        def fake(url, **kwargs):
            if url.endswith("/simple/cgroupspy/"):
                return simple
            if url.endswith("/json") and VERSION in url:
                return version_doc
            return project

        with patch.object(verifier, "obj", side_effect=fake):
            with self.assertRaises(verifier.Refusal):
                verifier.pypi_complete(manifest())


class StageTests(unittest.TestCase):
    def test_stage_downloads_only_pair_and_refuses_existing_destination(self):
        value = manifest()
        checksums = "".join(
            f"{value['assets'][name]['sha256']}  {name}\n" for name in sorted(NAMES) if name != "SHA256SUMS"
        ).encode("ascii")

        def fake(url, **kwargs):
            asset_id = int(url.rsplit("/", 1)[1])
            return checksums if asset_id == 3 else BYTES[NAMES[asset_id - 1]]

        with tempfile.TemporaryDirectory() as root:
            destination = Path(root) / "new"
            with patch.object(
                verifier,
                "verify",
                return_value={name: BYTES[name] for name in NAMES if name != "SHA256SUMS"},
            ) as verify:
                verifier.stage(value, destination)
            verify.assert_called_once_with(value)
            self.assertEqual({p.name for p in destination.iterdir()}, set(NAMES) - {"SHA256SUMS"})
            with self.assertRaises(verifier.Refusal):
                verifier.stage(value, destination)

    def test_stage_does_not_create_on_bad_sha(self):
        value = manifest()
        value["assets"][NAMES[0]]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as root:
            destination = Path(root) / "new"
            with patch.object(verifier, "verify", side_effect=verifier.Refusal("bad SHA")):
                with self.assertRaises(verifier.Refusal):
                    verifier.stage(value, destination)
            self.assertFalse(destination.exists())


class PublicationBoundaryTests(unittest.TestCase):
    def test_workflow_uses_one_pinned_publisher_for_the_pair(self):
        source = (Path(__file__).resolve().parents[1] / verifier.WORKFLOW).read_text()
        before, rest = source.split("\n  publish:\n")
        publish, after = rest.split("\n  reconcile:\n")
        self.assertIn("paths: [releases/pypi/final.json]", before)
        self.assertIn("github.event_name == 'push'", publish)
        self.assertIn("environment: pypi", publish)
        self.assertEqual(source.count("id-token: write"), 1)
        self.assertNotIn("id-token:", before + after)
        self.assertNotIn("actions/checkout", publish + after)
        self.assertNotIn("secrets.", source)
        self.assertNotIn("password:", source)
        self.assertNotIn("pip install", publish)
        self.assertEqual(
            source.count("pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086"), 1
        )
        self.assertIn("attestations: true", publish)
        self.assertIn("skip-existing: false", publish)
        self.assertIn(' stage "$root/final.json" "$GITHUB_WORKSPACE/dist"', publish)
        self.assertIn(' complete "$root/final.json"', after)
        self.assertEqual(source.count(hashlib.sha256(Path(verifier.__file__).read_bytes()).hexdigest()), 3)

    def test_checkout_workflow_exercises_legacy_and_modern_matrix(self):
        ci = (Path(__file__).resolve().parents[1] / verifier.CI_PATH).read_text()
        self.assertIn("python -ISB ci/test_verify_pypi.py", ci)
        self.assertNotIn("cgroupspy-0.3.0.tar.gz", ci)
        self.assertIn("cgroupspy-$version.tar.gz", ci)
        self.assertEqual(len(verifier.JOBS), 13)
        for name in ("distributions", "linux-integration", "legacy-python (2.7)", "python (3.15)"):
            for operation in verifier.JOBS[name]:
                self.assertIn(operation.removeprefix("Run "), ci)

    def test_only_confirmed_json_404_is_vacancy(self):
        m = manifest()

        def read(url, **kwargs):
            if "simple" in url:
                return {"name": "cgroupspy", "files": [], "versions": []}
            return {"info": {"name": "cgroupspy"}, "releases": {}}

        with patch.object(verifier, "obj", side_effect=read), patch.object(
            verifier, "request", return_value=b'{"message": "Not Found"}'
        ) as req:
            verifier.pypi_absent(m)
            req.assert_called_once_with("https://pypi.org/pypi/cgroupspy/0.3.1/json", status=404)
            req.return_value = b'{"message": "Unknown"}'
            with self.assertRaises(verifier.Refusal):
                verifier.pypi_absent(m)

    def test_principal_separation(self):
        first = {"login": "rjcloudsigma", "id": 8023624, "type": "User"}
        second = {"login": "snowcrash-cs", "id": 258657445, "type": "User"}
        self.assertTrue(verifier.user(first))
        self.assertTrue(verifier.user(second, True))
        self.assertFalse(verifier.user(first, True))
        self.assertFalse(verifier.user(second))
        self.assertFalse(verifier.user(dict(second, type="Bot"), True))

    def test_no_upload_command(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "final.json"
            path.write_text(json.dumps(manifest()))
            with self.assertRaises(verifier.Refusal):
                verifier.main(["verify_pypi.py", "publish", str(path)])


class QualificationInputTests(unittest.TestCase):
    def setUp(self):
        import base64

        self.root = Path(__file__).resolve().parents[1]
        self.source = "a" * 40
        self.rows = {}
        self.assertEqual(
            set(verifier.CI_INPUTS),
            {".github/workflows/ci.yml", "tests/integration_linux.py", "requirements/test.txt"},
        )
        for n in verifier.CI_INPUTS:
            data = (self.root / n).read_bytes()
            self.rows[verifier.API + "/contents/" + n + "?ref=" + self.source] = {
                "path": n,
                "type": "file",
                "encoding": "base64",
                "size": len(data),
                "content": base64.encodebytes(data).decode("ascii"),
            }

    def test_pinned_inputs_match_reviewed_commands(self):
        with patch.object(verifier, "obj", side_effect=self.rows.__getitem__) as fetch:
            verifier.qualification_inputs(self.source)
            self.assertEqual(fetch.call_count, 3)

    def test_changed_commands_rejected_even_with_same_job_labels(self):
        import base64

        ci = self.rows[verifier.API + "/contents/" + verifier.CI_PATH + "?ref=" + self.source]
        before = base64.b64decode(ci["content"])
        changed = before.replace(b"python -m nose2 -v", b"echo test-skipped")
        self.assertNotEqual(before, changed)
        ci.update(size=len(changed), content=base64.encodebytes(changed).decode("ascii"))
        with patch.object(verifier, "obj", side_effect=self.rows.__getitem__), patch.object(
            verifier, "official"
        ) as job:
            with self.assertRaisesRegex(verifier.Refusal, "unreviewed CI"):
                verifier.qualification(manifest())
            job.assert_not_called()

    def test_moved_or_missing_integration_input_refused(self):
        row = self.rows[verifier.API + "/contents/tests/integration_linux.py?ref=" + self.source]
        row["type"] = "symlink"
        with patch.object(verifier, "obj", side_effect=self.rows.__getitem__), self.assertRaises(
            verifier.Refusal
        ):
            verifier.qualification_inputs(self.source)


if __name__ == "__main__":
    unittest.main()
