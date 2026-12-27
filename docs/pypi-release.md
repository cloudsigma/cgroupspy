# Publishing a signed cgroupspy release

This is a release procedure, not evidence of publication. `workflow_dispatch`
only runs offline checks. A push of a new `releases/pypi/final.json` on the
protected `master` branch is the only upload trigger. Do not add that file
in a source, workflow or documentation PR.

## Before preparing the manifest

1. Protect `master` with a PR requirement, current successful CI, no bypass
   and a squash-only path for promotion. Require a named release environment
   `pypi`, limited to `master`, with `rjcloudsigma` as reviewer, self-review
   disabled and no administrator bypass. Independently check the repository
   and environment configuration, not just the green checks.
2. The PyPI project owner configures a [Trusted Publisher](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)
   on the existing project: owner `cloudsigma`, repository `cgroupspy`, workflow
   `pypi-release.yml`, environment `pypi`. Check that no broader matching entry
   exists. No PyPI password or API token is used. Pin repository variables
   `PYPI_PROMOTER_LOGIN` and `PYPI_PROMOTER_ID` to the approved independent
   operator `snowcrash-cs` and their verified GitHub ID. Check for shadows.
3. Qualify the exact protected source commit. Require all 13 jobs in the first
   successful push CI attempt, including legacy interpreters, distributions,
   and both Linux integration steps. See [testing](testing.md). Build in a
   clean environment. Check metadata, test the packaged source, and install
   each file separately in a new environment. Compare modules to the source.
   Preserve the Python 2.7 and Python 3.6+ compatibility contract.
   Do not change CI commands under existing job names. The verifier checks
   the complete CI workflow, Linux integration script and test requirements
   at the signed source revision against reviewed SHA-256 values. A change to
   these inputs needs explicit review and a corresponding verifier pin update.
4. The owner signs an annotated `vX.Y.Z` tag on the verified source. Confirm
   the tag object and destination independently. Do not move a published tag
   or replace an earlier release. Create the stable GitHub release with its
   full source SHA as the target, the exact universal wheel, `.tar.gz` source
   archive and `SHA256SUMS`. Use sorted ASCII lines with lowercase SHA-256,
   two spaces, filename and LF. Verify the public downloads independently.

## Publication

Use a separate single-commit PR authored by `rjcloudsigma`. Add only the JSON
manifest with `schema` (integer `1`), `version` (without `v`), `commit` and
`tag_object` (full SHA strings), `release_id` and `ci_run_id` (integers), and
`assets` keyed by the three official filenames. Each entry contains exactly
`id`, `size` and `sha256`. No arbitrary URL or credential belongs in it.
Review each value against the source, CI, release and actual downloads.
Require fresh CI and an unchanged base. `snowcrash-cs` independently reviews
and squash-merges so the signed source is the merge's sole parent. The owner
verifies the exact merged tree and workflow before approving `pypi` personally.

Only the protected job can obtain an OIDC identity. It has no checkout or
build. It repeats verification after approval and stages the original two
packages, never the checksum file. A single pinned PyPA action handles the
pair and requests attestations. This is **not atomic**: one file can succeed
without the other. `skip-existing` is off. Do not use a second upload to
resolve ambiguity. Read-only index reconciliation runs separately; inspect
its outcome even after a failure or cancellation.

## Acceptance and cleanup

Confirm project, version and Simple index records, non-yanked exact file
sizes, hashes and downloads. Check both PEP 740 attestations, workflow and
run identities, and compare all historical hashes. Install from PyPI, the
GitHub wheel and the source archive in separate fresh environments. Verify
package origins, imports, versions and `pip check`. Keep the signed release
and checksums. Retire the spent manifest via a coordinator-only PR and verify
that no upload or new deployment occurred. Record the public version and both
installation routes in the README after publication. Restore temporary access
and release-only settings without removing standing protections.

On partial upload, stale evidence, failed identity checks or an unexpected
file, freeze publication and escalate to the owner. Do not rerun, overwrite,
delete or retag. Preserve evidence without credentials or signed download URLs.
