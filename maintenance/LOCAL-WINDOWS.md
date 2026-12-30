# Private Windows managed evaluation

The normal binary Release remains a NativeAOT Windows x64 build and the
distribution decision remains **pending**. The owner of a fork can
authorize its publication controls, but that does not itself document
permission from the relevant copyright holders.

## Build your own evaluation from source

Extract the verified source archive to an ordinary local directory; open a
terminal there. You'll need Git/Python to verify the source where applicable,
Python 3 to run the helper, and .NET SDK 10.0.405. Select a pre-existing SDK
or install the [official portable SDK](https://learn.microsoft.com/dotnet/core/install/windows#install-with-windows-powershell)
in a separate user-owned directory. The build helper doesn't install anything.
It has an explicit output directory; it creates a separate package cache and
SDK home there, restores only public packages and tests without Steam access.

```powershell
python maintenance/local_managed.py .\local-evaluation --dotnet C:\path\to\portable-dotnet\dotnet.exe
```

The output is a **private evaluation** ZIP, not a publishable candidate.
The extracted directory contains a Windows x64 apphost, its complete bundled
.NET runtime and individually replaceable managed DLLs. Keep it all together.
It does not require a system-wide runtime. It runs the offline suite before
packaging and probes the actual apphost on Windows. At run time the separate
managed assemblies (including SteamKit2.dll) are ordinary DLL dependencies.
That is more amenable to checking whether the user can run a modified
library than statically linked NativeAOT. It is not a validated legal
relinking determination or an approved distribution.

* DEPENDENCIES.json records the actual restored package archive hashes,
  source repository/commit metadata when supplied, declared license and
  runtime asset presence. Missing information is explicit. It does not
  include the actual dependencies' preferred-form source trees.
* THIRD-PARTY-NOTICES.txt preserves restored package and SDK notices.
* LOCAL-BUILD.json identifies copied source files and actual output bytes,
  included runtime and whether the Windows apphost was tested. A Windows
  managed apphost alone is not the program; verify the full package.
* Keep the exact modified source, dependency inventory and build materials
  alongside the private evaluation in case a future reproduction/relink
  assessment is requested.

## What remains unresolved for public distribution

The exact pinned upstream code refers to GPL version 2 and its original
maintainer explicitly selected that license:
[upstream issue #42](https://github.com/SteamRE/DepotDownloader/issues/42).
The restored protobuf-net and protobuf-net.Core 3.4.51 are Apache-2.0
([exact source license](https://github.com/protobuf-net/protobuf-net/blob/d3112d3a3f8e9506edaafa93e869da2de3085180/Licence.txt)).
The [Apache Software Foundation](https://apache.org/licenses/GPL-compatibility.html)
describes the GPLv2/Apache compatibility issue. We found no upstream
GPL-or-later grant or additional linking exception for the pinned source.
The official upstream Release is evidence of its own distribution practice,
not a new license or documented authorization for a separate distributor.
Changing NativeAOT to separate DLLs does not resolve the compatibility
question. See GPLv2 sections 2 and 3, and LGPLv2.1 sections 4 and 6.

Do not change the pending policy based only on acceptance of risk or a
successful build. An independent evaluation should establish the actual
redistribution basis and supply any required third-party preferred-form
source, build/configuration/installation and replacement/relink materials,
including evidence that the relevant replacement procedure works.
If that basis is absent, publish modified program source only and let
recipients perform their own private local builds. A source-only release
asset must not be labeled as the verified enhanced binary Release.

Nothing in this helper creates a tag, uploads an artifact, contacts an
account, changes the manual release policy or publishes a Release.

## Source-only Release naming

If the maintainer separately chooses to publish this verified source kit,
use a new source tag `source-batch-<source commit SHA first 16 lowercase hex>`
(on the full exact source commit), with title "DepotDownloader Workshop batch
Windows source build kit". Attach only the complete source archive named
`DepotDownloader-windows-build-source.zip` and `SOURCE-SHA256SUMS` (one
SHA256, two spaces, the exact archive name, newline). Do not designate this
as the latest enhanced binary Release. It intentionally has no executable,
runtime, dependency binaries or binary manifest; do not use the standard
`batch-` binary tag or the binary asset names.

The generated private evaluation directory or ZIP must never be included
in that source-only archive. Use the exact Git-blob source packaging method
documented in [README](README.md), then use the above names for this separate
source Release. Anyone downloading the source can build locally using the
instructions here.
