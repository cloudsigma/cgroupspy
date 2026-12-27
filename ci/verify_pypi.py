#!/usr/bin/env python3
"""Fail-closed local verifier for an independently reviewed cgroupspy release."""

import base64
import email.parser
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile
import time
import urllib.parse
import zipfile

REPO = "cloudsigma/cgroupspy"
API = "https://api.github.com/repos/" + REPO
REPO_ID, ORG_ID = 25821038, 2410618
ACTION_ACTOR, ACTION_ACTOR_ID = "snowcrash-cs", 258657445
WORKFLOW = ".github/workflows/pypi-release.yml"
MANIFEST = "releases/pypi/final.json"
CI_PATH, CI_ID = ".github/workflows/ci.yml", 400979093
# Changes to these qualification inputs require explicit review and new pins.
# Do not derive the expected hashes from the source under evaluation.
CI_INPUTS = {
    ".github/workflows/ci.yml": "87434e45626673e518587739c90a5f6df2fee9dec068f2da46667f81e45dc0cd",
    "tests/integration_linux.py": "a69465d0214ab39c0a1aada2b5b14238e992a655d4d5a9fd89b95e142f87fb45",
    "requirements/test.txt": "60190f66112d33a6efc90260d00e2d9377dae5a6ecd19fb44461920be3e49c0b",
}
MAX = 32 * 1024 * 1024
JOBS = {
    "distributions": {
        "Check the release verifier and publication boundaries offline",
        "Run python -m build",
        "Run python -m twine check dist/*",
        "Test installed wheel outside the checkout",
        "Test source distribution includes runnable tests",
    },
    "linux-integration": {
        "Verify commands in a disposable delegated cgroup v2 subtree",
        "Verify legacy v1 membership commands in a private mount namespace",
    },
    **{
        f"legacy-python ({v})": {
            "Install the release wheel using legacy packaging tools",
            "Verify release wheel imports outside the checkout",
            "Test legacy contract and new APIs",
        }
        for v in ("2.7", "3.6", "3.7", "3.8")
    },
    **{
        f"python ({v})": {"Run python -m nose2 -v"}
        for v in ("3.9", "3.10", "3.11", "3.12", "3.13", "3.14", "3.15")
    },
}
ASSET_HOSTS = {
    "api.github.com",
    "pypi.org",
    "files.pythonhosted.org",
    "release-assets.githubusercontent.com",
}


class Refusal(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Refusal(reason)


def pairs(items):
    result = {}
    for key, value in items:
        need(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def validate(m):
    need(
        type(m) is dict
        and set(m) == {"schema", "version", "commit", "tag_object", "release_id", "ci_run_id", "assets"},
        "manifest schema",
    )
    need(type(m["schema"]) is int and m["schema"] == 1, "schema")
    version = m["version"]
    need(
        type(version) is str
        and re.fullmatch(r"(?:0\.(?:[3-9]|[1-9][0-9]+)|[1-9][0-9]*\.[0-9]+)\.(?:0|[1-9][0-9]*)", version)
        and version != "0.3.0",
        "stable release version",
    )
    for key in ("commit", "tag_object"):
        need(type(m[key]) is str and re.fullmatch(r"[0-9a-f]{40}", m[key]), key)
    for key in ("release_id", "ci_run_id"):
        need(type(m[key]) is int and m[key] > 0, key)
    names = {f"cgroupspy-{version}-py2.py3-none-any.whl", f"cgroupspy-{version}.tar.gz", "SHA256SUMS"}
    assets = m["assets"]
    need(type(assets) is dict and set(assets) == names, "asset inventory")
    for name, pin in assets.items():
        need(
            type(pin) is dict
            and set(pin) == {"id", "size", "sha256"}
            and type(pin["id"]) is int
            and pin["id"] > 0
            and type(pin["size"]) is int
            and 0 < pin["size"] <= MAX
            and type(pin["sha256"]) is str
            and re.fullmatch(r"[0-9a-f]{64}", pin["sha256"]),
            "asset pin",
        )
    need(len({p["id"] for p in assets.values()}) == 3, "duplicate asset ID")
    return m


def load(path):
    p = Path(path)
    st = p.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= 65536, "manifest file")
    return validate(json.loads(p.read_bytes(), object_pairs_hook=pairs))


def request(url, limit=MAX, accept="application/json", asset=False, status=200):
    p = urllib.parse.urlsplit(url)
    need(p.scheme == "https" and p.netloc in ASSET_HOSTS and not p.fragment, "URL origin")
    conn = http.client.HTTPSConnection(p.hostname, timeout=20)
    try:
        conn.request(
            "GET",
            p.path + (("?" + p.query) if p.query else ""),
            headers={
                "User-Agent": "cloudsigma-cgroupspy-release-verifier",
                "Accept": accept,
                "Accept-Encoding": "identity",
            },
        )
        response = conn.getresponse()
        if asset and p.netloc == "api.github.com" and response.status == 302:
            target = urllib.parse.urlsplit(response.getheader("Location", ""))
            need(
                target.scheme == "https"
                and target.netloc == "release-assets.githubusercontent.com"
                and not target.fragment,
                "asset redirect origin",
            )
            conn.close()
            return request(response.getheader("Location"), limit, accept, False, 200)
        need(
            response.status == status and not response.getheader("Location"), "HTTP " + str(response.status)
        )
        data = response.read(limit + 1)
        need(
            0 < len(data) <= limit and response.getheader("Content-Encoding") in (None, "identity"),
            "response size/encoding",
        )
        need(response.getheader("Content-Length") in (None, str(len(data))), "response length")
        return data
    finally:
        conn.close()


def obj(url, **kwargs):
    return json.loads(request(url, **kwargs), object_pairs_hook=pairs)


def metadata(data, version):
    headers = email.parser.BytesHeaderParser().parsebytes(data)
    py = headers.get_all("Requires-Python", [])
    need(
        len(py) == 1
        and sorted(x.strip() for x in py[0].split(","))
        == sorted([">=2.7"] + [f"!=3.{x}.*" for x in range(6)]),
        "interpreter contract",
    )
    need(
        not headers.defects
        and headers.get_all("Name") == ["cgroupspy"]
        and headers.get_all("Version") == [version],
        "distribution metadata",
    )


def inspect_packages(m, data):
    version = m["version"]
    wheel = next(n for n in data if n.endswith(".whl"))
    with zipfile.ZipFile(io.BytesIO(data[wheel])) as archive:
        name = f"cgroupspy-{version}.dist-info/METADATA"
        members = archive.infolist()
        need(
            len(members) < 250
            and len(members) == len(set(archive.namelist()))
            and all(
                x.filename == x.orig_filename
                and not x.filename.startswith("/")
                and ".." not in Path(x.filename).parts
                and "\\" not in x.filename
                for x in members
            ),
            "wheel inventory",
        )
        wheel_metadata = f"cgroupspy-{version}.dist-info/WHEEL"
        need(archive.getinfo(wheel_metadata).file_size <= 8192, "wheel header size")
        wheel_headers = email.parser.BytesHeaderParser().parsebytes(archive.read(wheel_metadata))
        need(
            not wheel_headers.defects
            and sorted(wheel_headers.get_all("Tag", [])) == ["py2-none-any", "py3-none-any"]
            and wheel_headers.get("Root-Is-Purelib") == "true",
            "universal wheel tags",
        )
        need(
            archive.namelist().count(name) == 1 and archive.getinfo(name).file_size <= 32768,
            "wheel metadata bounds",
        )
        wheel_meta = archive.read(name)
        metadata(wheel_meta, version)
    sdist = next(n for n in data if n.endswith(".tar.gz"))
    root, found = f"cgroupspy-{version}", False
    with tarfile.open(fileobj=io.BytesIO(data[sdist]), mode="r:gz") as archive:
        seen = set()
        for member in archive:
            parts = member.name.split("/")
            need(
                len(seen) < 250
                and parts[0] == root
                and member.name not in seen
                and all(x not in ("", ".", "..") and "\\" not in x for x in parts)
                and (member.isdir() or (member.isfile() and not member.issparse())),
                "unsafe sdist member",
            )
            seen.add(member.name)
            if member.name == root + "/PKG-INFO":
                need(member.size <= 32768, "sdist metadata bounds")
                info = archive.extractfile(member).read(32769)
                metadata(info, version)
                need(info == wheel_meta, "wheel and source metadata differ")
                found = True
    need(found, "missing PKG-INFO")


def user(value, promoter=False):
    identity = (ACTION_ACTOR, ACTION_ACTOR_ID) if promoter else ("rjcloudsigma", 8023624)
    return (value["login"], value["id"], value["type"]) == (*identity, "User")


def signed(record, sha):
    proof = record["verification"] if "verification" in record else record["commit"]["verification"]
    need(
        record["sha"] == sha and proof["verified"] is True and proof["reason"] == "valid", "GitHub signature"
    )


def protected(sha):
    branch = obj(API + "/branches/master")
    need(branch["protected"] is True and branch["commit"]["sha"] == sha, "protected master moved")


def official(rid, sha, workflow, path, promoter):
    run = obj(API + f"/actions/runs/{rid}")
    need(
        run["id"] == rid
        and run["workflow_id"] == workflow
        and run["path"] == path
        and run["event"] == "push"
        and run["head_branch"] == "master"
        and run["head_sha"] == sha
        and run["run_attempt"] == 1
        and run["repository"]["id"] == run["head_repository"]["id"] == REPO_ID
        and user(run["actor"], promoter)
        and user(run["triggering_actor"], promoter),
        "official push identity",
    )
    return run


def qualification_inputs(source):
    need(re.fullmatch("[0-9a-f]{40}", source), "unqualified revision")
    for path, expected in CI_INPUTS.items():
        record = obj(API + "/contents/" + path + "?ref=" + source)
        need(
            record["path"] == path
            and record["type"] == "file"
            and record["encoding"] == "base64"
            and type(record["size"]) is int
            and 0 < record["size"] <= 262144,
            "CI source identity",
        )
        data = base64.b64decode(record["content"].replace("\n", ""), validate=True)
        need(
            len(data) == record["size"] and hashlib.sha256(data).hexdigest() == expected,
            "unreviewed CI definition or integration inputs",
        )


def qualification(m):
    rid = m["ci_run_id"]
    source = m["commit"]
    qualification_inputs(source)
    run = official(rid, source, CI_ID, CI_PATH, False)
    need(run["status"] == "completed" and run["conclusion"] == "success", "source CI not green")
    jobs = obj(API + f"/actions/runs/{rid}/attempts/1/jobs?per_page=100")
    rows = jobs["jobs"]
    need(
        jobs["total_count"] == len(JOBS) == len(rows) == len({j["id"] for j in rows})
        and {j["name"] for j in rows} == set(JOBS),
        "CI job matrix",
    )
    for job in rows:
        need(
            job["run_id"] == rid
            and job["run_attempt"] == 1
            and job["head_sha"] == source
            and job["head_branch"] == "master"
            and job["status"] == "completed"
            and job["conclusion"] == "success"
            and JOBS[job["name"]] <= {step["name"] for step in job["steps"]}
            and all(
                step["status"] == "completed" and step["conclusion"] == "success" for step in job["steps"]
            ),
            "CI job steps",
        )


def promotion(master, source):
    final = obj(API + "/commits/" + master)
    signed(final, master)
    need(
        [x["sha"] for x in final["parents"]] == [source]
        and [(x["filename"], x["status"]) for x in final["files"]] == [(MANIFEST, "added")],
        "manifest-only squash",
    )
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes(), object_pairs_hook=pairs)
    need(
        event["ref"] == "refs/heads/master"
        and event["before"] == source
        and event["after"] == master
        and all(event[x] is False for x in ("forced", "created", "deleted")),
        "exact non-forced push",
    )
    prs = obj(API + "/commits/" + master + "/pulls?per_page=100")
    need(len(prs) == 1, "ambiguous PR provenance")
    pr = prs[0]
    n = pr["number"]
    head = pr["head"]["sha"]
    need(
        type(n) is int and n > 0 and re.fullmatch("[0-9a-f]{40}", head) and head not in (master, source),
        "PR number and head",
    )
    exact = obj(API + "/pulls/" + str(n))
    for row in (pr, exact):
        need(
            row["state"] == "closed"
            and row["number"] == n
            and row["merged_at"]
            and row["merged_at"] == pr["merged_at"]
            and row["merge_commit_sha"] == master
            and row["base"]["ref"] == "master"
            and row["base"]["sha"] == source
            and row["base"]["repo"]["id"] == row["head"]["repo"]["id"] == REPO_ID
            and row["head"]["sha"] == head
            and row["head"]["ref"] == pr["head"]["ref"]
            and user(row["user"]),
            "manifest PR",
        )
    need(
        exact["merged"] is True
        and exact["commits"] == exact["changed_files"] == 1
        and user(exact["merged_by"], True),
        "independent PR merger",
    )
    commit = obj(API + "/commits/" + head)
    need(
        commit["sha"] == head
        and [x["sha"] for x in commit["parents"]] == [source]
        and user(commit["author"])
        and user(commit["committer"])
        and commit["commit"]["tree"]["sha"] == final["commit"]["tree"]["sha"],
        "PR candidate tree",
    )


def github_verify(m):
    repo = obj(API)
    need(
        repo["id"] == REPO_ID
        and repo["full_name"] == REPO
        and repo["owner"]["id"] == ORG_ID
        and repo["default_branch"] == "master"
        and repo["fork"] is False
        and repo["private"] is False,
        "repository identity",
    )
    master = os.environ["GITHUB_SHA"]
    source = m["commit"]
    version = m["version"]
    rid = os.environ.get("GITHUB_RUN_ID", "")
    need(re.fullmatch("[1-9][0-9]{0,18}", rid) and int(rid) != m["ci_run_id"], "publisher run ID")
    protected(master)
    wf = obj(API + "/actions/workflows/pypi-release.yml")
    need(
        wf["path"] == WORKFLOW and wf["state"] == "active" and type(wf["id"]) is int and wf["id"] > 0,
        "publisher workflow",
    )
    official(int(rid), master, wf["id"], WORKFLOW, True)
    promotion(master, source)
    qualification(m)
    ref = obj(API + "/git/ref/tags/v" + version)
    need(
        ref["ref"] == "refs/tags/v" + version
        and ref["object"]["type"] == "tag"
        and ref["object"]["sha"] == m["tag_object"],
        "annotated tag pin",
    )
    tag = obj(API + "/git/tags/" + m["tag_object"])
    signed(tag, m["tag_object"])
    need(
        tag["tag"] == "v" + version and tag["object"]["type"] == "commit" and tag["object"]["sha"] == source,
        "signed tag target",
    )
    source_commit = obj(API + "/commits/" + source)
    signed(source_commit, source)
    need(user(source_commit["author"]), "source author")
    for path in ("/releases/" + str(m["release_id"]), "/releases/tags/v" + version):
        release = obj(API + path)
        need(
            release["id"] == m["release_id"]
            and release["tag_name"] == "v" + version
            and release["target_commitish"] == source
            and not release["draft"]
            and not release["prerelease"]
            and release["published_at"]
            and user(release["author"]),
            "release identity",
        )
        need(
            {x["name"] for x in release["assets"]} == set(m["assets"]) and len(release["assets"]) == 3,
            "release assets",
        )
        for asset in release["assets"]:
            pin = m["assets"][asset["name"]]
            need(
                asset["id"] == pin["id"]
                and asset["size"] == pin["size"]
                and asset["state"] == "uploaded"
                and asset["digest"] == "sha256:" + pin["sha256"]
                and user(asset["uploader"]),
                "release asset pin",
            )


def pypi_absent(m):
    project = obj("https://pypi.org/pypi/cgroupspy/json")
    simple = obj("https://pypi.org/simple/cgroupspy/", accept="application/vnd.pypi.simple.v1+json")
    indexed = {
        x["filename"]
        for x in simple["files"]
        if x["filename"].startswith((f"cgroupspy-{m['version']}-", f"cgroupspy-{m['version']}."))
    }
    need(
        project["info"]["name"] == simple["name"] == "cgroupspy"
        and m["version"] not in project["releases"]
        and not indexed
        and m["version"] not in simple["versions"],
        "PyPI version not absent",
    )
    version_url = f"https://pypi.org/pypi/cgroupspy/{m['version']}/json"
    response = request(version_url, status=404)
    need(
        json.loads(response, object_pairs_hook=pairs) == {"message": "Not Found"},
        "ambiguous PyPI version response",
    )


def release_bytes(m):
    payload = {}
    for name, pin in m["assets"].items():
        data = request(
            API + "/releases/assets/" + str(pin["id"]),
            limit=pin["size"],
            accept="application/octet-stream",
            asset=True,
        )
        need(
            len(data) == pin["size"] and hashlib.sha256(data).hexdigest() == pin["sha256"],
            "GitHub asset bytes",
        )
        payload[name] = data
    sums = payload["SHA256SUMS"]
    expected = "".join(
        f"{m['assets'][name]['sha256']}  {name}\n" for name in sorted(payload) if name != "SHA256SUMS"
    ).encode("ascii")
    need(sums == expected, "SHA256SUMS pair")
    del payload["SHA256SUMS"]
    inspect_packages(m, payload)
    return payload


def verify(m):
    need(
        os.environ.get("GITHUB_REPOSITORY") == REPO
        and os.environ.get("GITHUB_REPOSITORY_ID") == str(REPO_ID)
        and os.environ.get("GITHUB_REPOSITORY_OWNER_ID") == str(ORG_ID),
        "runner repository",
    )
    need(
        os.environ.get("GITHUB_EVENT_NAME") == "push"
        and os.environ.get("GITHUB_REF") == "refs/heads/master"
        and os.environ.get("GITHUB_REF_PROTECTED") == "true"
        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
        and os.environ.get("GITHUB_ACTOR") == ACTION_ACTOR
        and os.environ.get("GITHUB_TRIGGERING_ACTOR") == ACTION_ACTOR
        and os.environ.get("GITHUB_ACTOR_ID") == str(ACTION_ACTOR_ID)
        and os.environ.get("GITHUB_WORKFLOW_REF") == REPO + "/" + WORKFLOW + "@refs/heads/master"
        and os.environ.get("GITHUB_WORKFLOW_SHA") == os.environ.get("GITHUB_SHA")
        and re.fullmatch(r"[0-9a-f]{40}", os.environ.get("GITHUB_SHA", "")),
        "runner authority/context",
    )
    need(
        os.environ.get("PYPI_PROMOTER_LOGIN") == ACTION_ACTOR
        and os.environ.get("PYPI_PROMOTER_ID") == str(ACTION_ACTOR_ID),
        "promoter pins",
    )
    github_verify(m)
    payload = release_bytes(m)
    pypi_absent(m)
    protected(os.environ["GITHUB_SHA"])
    return payload


def stage(m, destination):
    need(not destination.exists() and not destination.is_symlink(), "stage destination must be new")
    payload = verify(m)
    destination.mkdir(mode=0o700)
    for name, data in payload.items():
        with (destination / name).open("xb") as output:
            output.write(data)
    need({p.name for p in destination.iterdir()} == set(payload), "stage inventory")
    for name, data in payload.items():
        f = destination / name
        st = f.lstat()
        need(
            stat.S_ISREG(st.st_mode)
            and st.st_nlink == 1
            and st.st_size == len(data)
            and f.read_bytes() == data,
            "staged bytes",
        )


def pypi_complete(m):
    project = obj("https://pypi.org/pypi/cgroupspy/json")
    simple = obj("https://pypi.org/simple/cgroupspy/", accept="application/vnd.pypi.simple.v1+json")
    version = obj(f"https://pypi.org/pypi/cgroupspy/{m['version']}/json")
    expected = {n for n in m["assets"] if n != "SHA256SUMS"}
    need(
        project["info"]["name"] == simple["name"] == version["info"]["name"] == "cgroupspy"
        and version["info"]["version"] == m["version"],
        "PyPI identity",
    )
    rows = version["urls"]
    recorded = project["releases"].get(m["version"], [])
    need(
        len(rows) == len(recorded) == len(expected)
        and {x["filename"] for x in rows} == expected
        and {x["filename"] for x in recorded} == expected,
        "PyPI inventory",
    )
    index = {x["filename"]: x for x in simple["files"]}
    version_prefixes = (f"cgroupspy-{m['version']}-", f"cgroupspy-{m['version']}.")
    indexed_release = {x["filename"] for x in simple["files"] if x["filename"].startswith(version_prefixes)}
    need(len(index) == len(simple["files"]) and indexed_release == expected, "PyPI Simple inventory")
    for row in rows:
        name, pin = row["filename"], m["assets"][row["filename"]]
        item = index[name]
        (original,) = [x for x in recorded if x["filename"] == name]
        need(
            all(original[k] == row[k] for k in ("url", "size", "yanked", "digests"))
            and original["yanked"] is False
            and item["yanked"] is False,
            "project and version disagree",
        )
        need(
            not row.get("yanked", False)
            and not item.get("yanked", False)
            and row["size"] == pin["size"]
            and row["digests"]["sha256"] == pin["sha256"]
            and item["size"] == pin["size"]
            and item["hashes"]["sha256"] == pin["sha256"]
            and item["url"] == row["url"],
            "PyPI file metadata",
        )
        location = urllib.parse.urlsplit(row["url"])
        need(
            location.scheme == "https"
            and location.netloc == "files.pythonhosted.org"
            and location.path.endswith("/" + name)
            and not location.query
            and not location.fragment,
            "PyPI file origin",
        )
        data = request(row["url"], limit=pin["size"], accept="application/octet-stream")
        need(
            len(data) == pin["size"] and hashlib.sha256(data).hexdigest() == pin["sha256"], "PyPI file bytes"
        )


def complete(m):
    for delay in (0, 5, 10, 20, 30, 45, 60):
        try:
            if delay:
                time.sleep(delay)
            pypi_complete(m)
            return
        except (Refusal, OSError, http.client.HTTPException, json.JSONDecodeError):
            if delay == 60:
                raise


def main(argv):
    need(
        len(argv) in (3, 4),
        "usage: verify_pypi.py verify manifest | stage manifest destination | complete manifest",
    )
    command, manifest = argv[1], load(argv[2])
    if command == "verify" and len(argv) == 3:
        verify(manifest)
    elif command == "stage" and len(argv) == 4:
        stage(manifest, Path(argv[3]))
    elif command == "complete" and len(argv) == 3:
        complete(manifest)
    else:
        raise Refusal("command arguments")


if __name__ == "__main__":
    try:
        main(sys.argv)
    except Exception as exc:
        print("refused:", str(exc) if isinstance(exc, Refusal) else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
