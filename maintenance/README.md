# Maintaining the Workshop batch patch

This is an independently maintained DepotDownloader source extension, not an official release.
No repository write is required to check a candidate. The candidate workflow runs offline
product tests, not a live Steam login or Workshop download. It does not sync a branch, open
a pull request, publish a tag, or submit any package. The default distribution decision is
**pending**: do not distribute the built executable, even as a temporary public Actions artifact.

## Source and patch pin

The public upstream is `https://github.com/SteamRE/DepotDownloader.git`, branch `master`.
`series.json` defines the common Git ancestor, ordered full feature commit IDs, accepted
upstream checkpoint and exact .NET SDK. The patch commits must form one non-merge
parent chain and remain reachable from the protected fork default branch. They may not
modify workflow or maintenance controls. The series SHA256 is over ASCII canonical JSON
of `{"baseCommit":...,"commits":[...]}` (sorted keys, no spaces, a single final LF). For
the initial pin it is `4e3ea08894ef56dd1a551131f0301269ceb7defd0e760532a0b4d1b5ae587221`.
The upstream SHA and series, not a product version string, identify the code to rebuild.

The collector pins upstream by its full, public SHA, replays the reviewed commits in order
with `git cherry-pick --no-commit` in a disposable worktree and records its Git tree.
Upstream divergence, empty/already-applied commits, a conflict, unknown/changed inherited
workflows, a control-directory collision, nonregular tracked files or a changed guard stops
the run. No conflict is resolved automatically; no fallback unpatched binary is produced.

The source ZIP is made from exact Git blobs, never from a working directory: patched
upstream files plus the fork's guarded workflows and maintenance files. It includes the
GPL text, original credits, marked changes, offline tests, build instructions and controls.
Names, modes, ZIP member order and timestamps are fixed. It contains no Git database,
NuGet packages, build outputs, PDBs or untracked files. New upstream product code may
pass as a trial, but until this composed source equals the fork default commit, it cannot
be uploaded as a binary candidate or released. Inspect the full upstream delta, including
build scripts and dependencies, before integrating. A source archive of the modified
program alone is not proof that a self-contained binary can be redistributed.

## Enable and update deliberately

1. Review the source on the fork default branch. Keep Actions disabled until **all three
   inherited workflow guards** are present there. Protect that branch and tag creation;
   only update refs containing these guards. Do not bulk-push old upstream branches/tags
   or replace the guarded branch with a raw upstream ref. Workflows on an unguarded
   historical ref cannot be disabled by a file that exists only on another ref.
2. When explicitly enabled, `depot-candidate.yml` checks Tuesdays at **06:37 UTC**, or
   by manual dispatch on the default branch. It requires a public fork of the upstream.
   A manual run builds even an unchanged revision; a schedule skips the accepted SHA or
   an already-successful exact upstream/control pair visible in the last 32 successful
   runs. After GitHub run-history expiry it may repeat that check. A failed candidate
   may be retried. No mutable cache or bookkeeping branch is needed. Fork schedules are
   not automatically enabled; they can be delayed or disabled after prolonged inactivity.
3. Review an upstream change separately. Integrate the exact tested product content on
   the fork's default branch, retain both original history and pinned feature commits,
   keep the guards and fork controls, update `acceptedUpstream` only after review, and
   dispatch a new check. If upstream incorporated or changed part of the feature, create
   a newly reviewed single-parent feature series on the intended public base and update
   the lock. Never edit the old hash to claim the old review covers a new patch.
4. If upstream changes its workflow list or any inherited job, audit the new events,
   privileges and publication destinations. Update the exact guard reconstruction and
   its tests deliberately. The upstream-only guard consists of a single condition on
   **every job**, preserving the upstream tag condition and the rest of the original
   job. The additional public-fork workflows reject the official and private repos.

The standard `ubuntu-24.04` check takes at most 8 minutes. Only a needed candidate starts
one standard `windows-2025` job (35-minute ceiling), with a pinned SDK; no matrix,
environment secrets, cache, larger or self-hosted runners. No Actions run is triggered by
a normal fork push/tag to guarded code or a published fork Release that would consume
the inherited build fleet or submit an official package. GitHub may still show skipped
inherited workflows. Public **standard runner compute** is free under GitHub's documented
rules; this is not a guarantee about storage/account billing. Retention is one day, at
most one artifact per eligible run, at most 96 MiB of named files. No binary artifact is
stored while distribution is pending. Runner logs contain only public build paths and
provenance, not a credential, item list or account session.

## Build, test and prepare source

Use a clean clone of this exact public source and a temporary directory. With Python 3,
Git and the .NET SDK pinned in the lock:

```sh
python -m unittest discover -s maintenance -p 'test_*.py'
dotnet restore tests/WorkshopBatch.Tests/WorkshopBatch.Tests.csproj --configfile maintenance/NuGet.Config
dotnet build tests/WorkshopBatch.Tests/WorkshopBatch.Tests.csproj --no-restore -c Release -p:ContinuousIntegrationBuild=true
dotnet run --project tests/WorkshopBatch.Tests --no-build --no-restore -c Release
dotnet DepotDownloader/bin/Release/net10.0/DepotDownloader.dll --capabilities
```

To prepare only the modified public source on a machine with Git/Python (no binary
or GitHub token), set these variables in a POSIX shell. `RUNNER_TEMP` must be fresh:

```sh
export UPSTREAM_COMMIT="$(python -c "import json; print(json.load(open('maintenance/series.json'))['acceptedUpstream'])")"
export PATCH_SERIES_SHA256="$(python -c "import sys; from pathlib import Path; sys.path.insert(0,'maintenance'); import candidate as c; p=Path.cwd(); print(c.series(p,c.oid(p,'HEAD'))[0]['sha256'])")"
export RUNNER_TEMP="$(mktemp -d)"
python maintenance/candidate.py source
```

The source-only output consists of `depot-assets/DepotDownloader-source.zip` and
`SHA256SUMS` under that temporary directory. It does not publish anything, and is not
a binary Release: do not use a `batch-` binary tag for it. A separately reviewed,
explicitly approved distribution of the modified program source need not contain or claim
clearance for third-party binaries.

The Windows job restores public packages via the checked-in NuGet config; it builds and runs
the full offline batch suite, then publishes `DepotDownloader/DepotDownloader.csproj` for
`win-x64` with `PublishAot=true`. That is a self-contained **NativeAOT** executable,
not the separately available framework-dependent upstream variant. It extracts the exact
packaged EXE to a fresh directory and checks exit 0, empty stderr and the exact JSON line
on stdout from `--capabilities`. No credentials, game account or live download are needed.
Package restore and the upstream SHA fetch are network steps; the product tests use
only synthetic fixtures. For local Windows builds use a fresh RUNNER_TEMP, the two
variables above, Python, matching SDK and the documented [.NET NativeAOT prerequisites](https://learn.microsoft.com/dotnet/core/deploying/native-aot/#prerequisites);
`python maintenance/candidate.py build` writes and tests the local candidate without uploading it.
A standard hosted image or native toolchain can change; do **not** assume two native
builds are byte-identical. Verify the actual bytes you intend to use.

## Distribution review remains closed by default

The exact upstream tree carries the GNU GPL version 2 text and program headers refer
to that file. A maintainer [selected GPLv2 specifically](https://github.com/SteamRE/DepotDownloader/issues/42).
The source at the pinned base does not establish a later-version grant or a linking
exception. The restored protobuf-net/Core 3.4.51 metadata specifies Apache-2.0;
the [Apache Software Foundation](https://apache.org/licenses/GPL-compatibility.html)
explains the potential GPLv2 compatibility issue. SteamKit2 4.0.0-Beta.2 also has
LGPL terms: its package expression says LGPL-2.1-only, while the supplied copyright
notice says 2.1 or later. Retain both, review the actual terms and the NativeAOT
relinking and corresponding-source obligations. A list of package URLs or a copy of
LICENSE alone does not establish compliance. Upstream's own historical [3.4.0 release](https://github.com/SteamRE/DepotDownloader/releases/tag/DepotDownloader_3.4.0)
includes separate framework/native offerings; this does not grant a fork additional rights.

The notice inventory includes actual available package license/notice text, versions,
source metadata and SDK notices, including build-only dependencies (so the list is not
by itself a link-map). A release needs documented compatible grants or an appropriately
reviewed dependency change, complete required materials for the exact binary, and
where applicable a validated way to relink with a modified library. Do not assume a
different wrapping format fixes a license conflict. Do not change `pending` to
`reviewed` merely because the build or tests pass.

Only after an independent distribution review, place the supporting
`maintenance/distribution/BASIS.md` and `RELINK.md` plus all required supporting source,
notices and materials in the source tree. List each material's full SHA256 in the
`materials` object of `distribution.json`; bind the review to the exact upstream Git SHA,
series SHA256 and complete notice-inventory SHA256. The two text files must explain the
actual rights basis and usable relinking/source procedure (or why a duty does not apply).
If the required materials cannot fit, redesign the source delivery before enabling
distribution. A human, not a Boolean or the test suite, must establish sufficiency.
A new upstream, patch or notice graph requires a new review. The default still permits
local development, source packaging and in-run build/test/hash verification.

## Manual release contract (only after clearance)

A successful candidate with an exact default-source match and a bound review may retain
one artifact. Review its EXE and both ZIPs independently. `depot-release.yml` only
accepts a manual dispatch on the public fork default branch: candidate run ID, full
upstream SHA, full patch-series SHA256, actual extracted EXE SHA256 and Windows ZIP
SHA256. `publish=false` verifies only. Missing/expired artifact, wrong origin/workflow,
stale control commit, conflict, changed source, digest mismatch or absent clearance
rejects publication. If expired, dispatch another candidate and review those actual bytes.

A read-only job reconstructs the complete source independently and checks all bytes.
Only a **separate optional publish job** has `contents: write`; it receives no PAT or
environment secret, never executes candidate code, rechecks the same artifact and pinned
manifest, creates a new tag on the exact reviewed source commit, uploads four assets to a
new draft, checks each server-reported digest, then makes the draft visible. No overwrite,
deletion, package registry, cross-repository publication or automatic latest designation.
A failure after creation may leave a tag or unpublished draft: inspect it manually;
do not reuse an existing name or overwrite a partial release. Keep this repository's
workflow files and access to its default branch protected.

* Tag: `batch-<upstream[0:12]>-<series[0:12]>-<exe[0:16]>`, lowercase hex. Full digests
  are mandatory. A short-ID collision stops on the existing tag.
* Assets: `DepotDownloader-windows-x64.zip`, `DepotDownloader-source.zip`,
  `manifest.json`, `SHA256SUMS`. Windows ZIP root entries: `DepotDownloader.exe`,
  `LICENSE`, `NOTICE.txt`, `THIRD-PARTY-NOTICES.txt`. The source ZIP has no wrapper.
* Manifest: `schemaVersion:1`, `name`, `tag`,
  `upstream:{repository,commit}`, `patchSeries:{baseCommit,commits,sha256}`,
  `build:{controlCommit,sourceTree,sdk,runtime,profile}`,
  `executable:{name,size,sha256}`, `assets:{<each ZIP>:{size,sha256}}` and
  `capabilities`. SHA256SUMS covers the manifest and both archives in ASCII name order,
  with lowercase SHA256, two spaces, filename, LF. The EXE hash is in the manifest.
* Capability (exactly one stdout line):
  `{"schemaVersion":1,"workshopBatch":{"version":1,"option":"-pubfile-list","input":"id-per-line","results":"ndjson"}}`.
  A release checksum from the same origin is an integrity check, not an independent signature.

References: [workflow event/default branch rules](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows),
[workflow syntax and permissions](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax),
[pinning Actions](https://docs.github.com/en/actions/reference/security/secure-use),
[GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions),
[artifact downloads](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts),
[release asset digests](https://docs.github.com/en/rest/releases/assets).

For a separate-DLL self-contained managed build that you can perform privately
from the source archive, see [Private Windows managed evaluation](LOCAL-WINDOWS.md).
That helper emits a dependency content/source inventory and a local build
manifest; it does not modify the binary Release protocol or clear its gate.
