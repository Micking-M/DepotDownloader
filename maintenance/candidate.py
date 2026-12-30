# Added by Maintenance Contributors on 2026-12-30. See LICENSE.
"""Offline maintenance primitives for DepotDownloader. No command here publishes."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

PUBLIC = 'https://github.com/SteamRE/DepotDownloader.git'
BRANCH = 'refs/heads/master'
ZIP = 'DepotDownloader-windows-x64.zip'
SOURCE = 'DepotDownloader-source.zip'
EXE = 'DepotDownloader.exe'
ASSETS = {ZIP, SOURCE, 'manifest.json', 'SHA256SUMS'}
CONTROLS = {'depot-candidate.yml', 'depot-release.yml'}
INHERITED = {'build.yml', 'sk2-ci.yml', 'winget.yml'}
CAP = {'schemaVersion': 1, 'workshopBatch': {'version': 1, 'option': '-pubfile-list', 'input': 'id-per-line', 'results': 'ndjson'}}
MAX = 96 * 1024**2
CAP_TEXT = json.dumps(CAP, separators=(',', ':'))
SHA = re.compile('[a-f0-9]{40}')
DIGEST = re.compile('[a-f0-9]{64}')


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def hash256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return (json.dumps(obj, ensure_ascii=True, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')


def file_info(data):
    return {'sha256': hash256(data), 'size': len(data)}


def checked_sha(value, n=40):
    need(isinstance(value, str) and (SHA if n == 40 else DIGEST).fullmatch(value), 'invalid full digest')
    return value


def command(args, *, cwd=None, **kw):
    return subprocess.run([str(a) for a in args], cwd=cwd, check=True, **kw)


def git(root, *args):
    return command(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.autocrlf=false', '-C', root, *args],
                   stdout=subprocess.PIPE).stdout


def oid(root, ref):
    return checked_sha(git(root, 'rev-parse', '--verify', ref).decode().strip())


def at(root, commit, path):
    return git(root, 'show', f'{commit}:{path}')


def series(root, control):
    data = json.loads(at(root, control, 'maintenance/series.json'))
    need(set(data) == {'schemaVersion', 'baseCommit', 'acceptedUpstream', 'commits', 'sdk'} and data['schemaVersion'] == 1,
         'unexpected series lock schema')
    base = checked_sha(data['baseCommit'])
    accepted = checked_sha(data['acceptedUpstream'])
    commits = data['commits']
    need(isinstance(commits, list) and 1 <= len(commits) <= 32 and len(set(commits)) == len(commits), 'invalid series')
    need(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', data['sdk']), 'invalid exact SDK')
    previous = base
    for sha in commits:
        checked_sha(sha)
        need(git(root, 'show', '-s', '--format=%P', sha).decode().strip() == previous, 'series must be a single-parent chain')
        git(root, 'merge-base', '--is-ancestor', sha, control)
        names = git(root, 'diff-tree', '--no-commit-id', '--name-only', '-r', '-z', previous, sha).split(b'\0')[:-1]
        need(names and not any(n.startswith((b'.github/', b'maintenance/')) for n in names), 'feature patch may not change controls')
        previous = sha
    info = {'baseCommit': base, 'commits': commits}
    return {**info, 'sha256': hash256(canonical(info))}, accepted, data['sdk']


def latest(root):
    out = git(root, 'ls-remote', '--refs', PUBLIC, BRANCH).decode().strip().split()
    need(len(out) == 2 and out[1] == BRANCH, 'upstream branch missing or ambiguous')
    return checked_sha(out[0])


def tree(root, rev):
    result = {}
    for line in git(root, 'ls-tree', '-r', '-z', rev).split(b'\0')[:-1]:
        header, raw = line.split(b'\t', 1)
        mode, typ, blob = header.decode('ascii').split(' ')
        name = raw.decode('utf-8')
        need(typ == 'blob' and mode in ('100644', '100755'), 'non-regular source member requires review')
        need(all(part not in ('', '.', '..', '.git') for part in name.split('/')) and not any(c in name for c in '\\:\r\n\x00'),
             'unsafe tracked source path')
        result[name] = (mode, checked_sha(blob))
    need(len({n.casefold() for n in result}) == len(result), 'case-ambiguous tracked source path')
    return result


def files(root, tree_map):
    # git blobs, never untracked files, transformed Windows working copies or build output.
    return {n: git(root, 'cat-file', 'blob', obj) for n, (_, obj) in sorted(tree_map.items())}


def upstream_workflows(mapping):
    prefix = '.github/workflows/'
    return {n[len(prefix):]: v for n, v in mapping.items() if n.startswith(prefix)}


def composed(root, ctl, upstream, patched_tree):
    p = tree(root, patched_tree)
    control = tree(root, ctl)
    _, accepted, _ = series(root, ctl)
    incoming = upstream_workflows(tree(root, upstream))
    need(incoming == upstream_workflows(tree(root, accepted)) and set(incoming) == INHERITED,
         'upstream workflow additions/edits require explicit guard review')
    need(not any(n.startswith('maintenance/') for n in p), 'upstream maintenance directory collision')
    need(set(upstream_workflows(control)) == CONTROLS | INHERITED, 'unknown control workflow')
    # An inherited job may only gain the repository guard; every original job must have it.
    # Validate by rebuilding each file from the upstream bytes, not just searching for an if string.
    for name, jobs in {'build.yml': ('build', 'linux-cross-compile', 'linux-musl-static', 'release'),
                       'sk2-ci.yml': ('build',), 'winget.yml': ('winget',)}.items():
        path = '.github/workflows/' + name
        original = at(root, upstream, path).decode()
        found_jobs = re.findall(r'^  ([A-Za-z0-9_-]+):\s*$', original.split('\njobs:\n', 1)[1], flags=re.M)
        need(set(found_jobs) == set(jobs) and len(found_jobs) == len(jobs), 'upstream job set changed')
        for job in jobs:
            pivot = '  ' + job + ':\n'
            need(original.count(pivot) == 1, 'unexpected job declaration')
            if job == 'release':
                prior = "    if: startsWith(github.ref, 'refs/tags/')"
                need(original.count(prior) == 1, 'unexpected upstream release trigger')
                original = original.replace(prior, "    if: github.repository == 'SteamRE/DepotDownloader' && startsWith(github.ref, 'refs/tags/')")
            else:
                original = original.replace(pivot, pivot + "    if: github.repository == 'SteamRE/DepotDownloader'\n")
        notice = '# Modified by Maintenance Contributors on 2026-12-30: run inherited jobs only in the upstream repository.\n'
        need((notice + original).encode() == at(root, ctl, path), 'missing or incorrect inherited job guard')
    p.update({n: v for n, v in control.items() if n.startswith(('maintenance/', '.github/workflows/'))})
    return p, p == control


def prepare(root, dest, upstream, expected_series, network=True):
    ctl = oid(root, 'HEAD')
    p, _, _ = series(root, ctl)
    checked_sha(upstream)
    need(checked_sha(expected_series, 64) == p['sha256'], 'series digest mismatch')
    if network:
        git(root, 'fetch', '--no-tags', '--no-recurse-submodules', PUBLIC, upstream)
        need(oid(root, 'FETCH_HEAD^{commit}') == upstream, 'upstream fetch did not match exact commit')
    git(root, 'merge-base', '--is-ancestor', p['baseCommit'], upstream)
    need(not dest.exists(), 'worktree destination must be new')
    git(root, 'worktree', 'add', '--quiet', '--detach', str(dest), upstream)
    for patch in p['commits']:
        before = oid(dest, 'HEAD^{tree}') if patch == p['commits'][0] else after
        git(dest, 'cherry-pick', '--no-commit', patch)
        after = checked_sha(git(dest, 'write-tree').decode().strip())
        need(before != after, 'empty replay requires review')
    composed(root, ctl, upstream, after)
    return after


def zip_bytes(entries, *, compress=False, modes=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        for n, data in sorted(entries.items()):
            info = zipfile.ZipInfo(n, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            mode = (modes or {}).get(n, '100644')
            info.external_attr = int(mode, 8) << 16
            info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
            z.writestr(info, data, compresslevel=9 if compress else None)
    return out.getvalue()


def source(root, control, upstream, patched_tree):
    combined, same = composed(root, control, upstream, patched_tree)
    contents = files(root, combined)
    need(contents['LICENSE'] == at(root, upstream, 'LICENSE'), 'upstream license not preserved')
    return zip_bytes(contents, modes={n: v[0] for n, v in combined.items()}), same


def tag(up, patch, executable):
    return f'batch-{checked_sha(up)[:12]}-{checked_sha(patch, 64)[:12]}-{checked_sha(executable, 64)[:16]}'


def sums(data):
    return ''.join(f'{hash256(data[n])}  {n}\n' for n in sorted(data)).encode('ascii')


def pe64(data):
    need(len(data) >= 0x100 and data[:2] == b'MZ', 'not a Windows executable')
    i = int.from_bytes(data[0x3c:0x40], 'little')
    need(64 <= i <= len(data)-26 and data[i:i+6] == b'PE\0\0d\x86' and data[i+24:i+26] == b'\x0b\x02',
         'not an AMD64 PE32+ executable')


def expected_manifest(root, ctl, up, patched_tree, exe, assets):
    p, _, sdk = series(root, ctl)
    return {'schemaVersion': 1, 'name': 'DepotDownloader', 'tag': tag(up, p['sha256'], hash256(exe)),
            'upstream': {'repository': 'SteamRE/DepotDownloader', 'commit': up}, 'patchSeries': p,
            'build': {'controlCommit': ctl, 'sourceTree': patched_tree, 'sdk': sdk, 'runtime': 'win-x64', 'profile': 'native-aot'},
            'executable': {'name': EXE, **file_info(exe)}, 'assets': {n: file_info(v) for n, v in assets.items()},
            'capabilities': CAP}


def distribution(root, ctl, up, patch, notice):
    policy = json.loads(at(root, ctl, 'maintenance/distribution.json'))
    need(set(policy) == {'schemaVersion', 'decision', 'upstreamCommit', 'patchSeriesSha256', 'noticesSha256', 'materials'} and policy['schemaVersion'] == 1, 'distribution policy schema mismatch')
    if policy['decision'] == 'pending':
        return False
    need(policy['decision'] == 'reviewed', 'unknown distribution decision')
    if (policy['upstreamCommit'], policy['patchSeriesSha256'], policy['noticesSha256']) != (up, patch, hash256(notice)):
        return False
    items = policy['materials']
    need(isinstance(items, dict) and {'maintenance/distribution/BASIS.md', 'maintenance/distribution/RELINK.md'} <= set(items),
         'documented redistribution and relinking assessment required')
    for name, digest in items.items():
        need(re.fullmatch(r'maintenance/distribution/([a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+[.][a-zA-Z0-9]+', name),
             'unsafe review material path')
        data = at(root, ctl, name)
        need(len(data) > 16 and checked_sha(digest, 64) == hash256(data), 'missing or changed review material')
    return True


def package(root, out, up, patched_tree, exe, notice):
    ctl = oid(root, 'HEAD')
    pe64(exe)
    need(not out.exists(), 'output directory must be new')
    src, matches = source(root, ctl, up, patched_tree)
    n = at(root, ctl, 'maintenance/NOTICE.txt')
    license_text = at(root, up, 'LICENSE')
    zipped = zip_bytes({EXE: exe, 'LICENSE': license_text, 'NOTICE.txt': n, 'THIRD-PARTY-NOTICES.txt': notice}, compress=True)
    data = {ZIP: zipped, SOURCE: src}
    manifest = expected_manifest(root, ctl, up, patched_tree, exe, data)
    data['manifest.json'] = canonical(manifest)
    data['SHA256SUMS'] = sums(data)
    need(sum(map(len, data.values())) <= MAX, 'candidate exceeds artifact size ceiling')
    out.mkdir(parents=True)
    for name, content in data.items():
        (out / name).write_bytes(content)
    cleared = distribution(root, ctl, up, manifest['patchSeries']['sha256'], notice)
    return manifest, matches, cleared


def verify(root, folder, up, patch, binary, archive, patched_tree, *, release=True):
    ctl = oid(root, 'HEAD')
    for val in (patch, binary, archive):
        checked_sha(val, 64)
    need(folder.is_dir() and {f.name for f in folder.iterdir()} == ASSETS, 'unexpected candidate file list')
    need(all(f.is_file() and not f.is_symlink() for f in folder.iterdir()) and sum(f.stat().st_size for f in folder.iterdir()) <= MAX,
         'invalid candidate file or size')
    data = {n: (folder / n).read_bytes() for n in ASSETS}
    need(data.pop('SHA256SUMS') == sums(data), 'checksum file mismatch')
    m = data.pop('manifest.json')
    src, matches = source(root, ctl, up, patched_tree)
    need(data[SOURCE] == src, 'corresponding source does not match independently reconstructed git blobs')
    need(hash256(data[ZIP]) == archive, 'reviewed archive digest mismatch')
    with zipfile.ZipFile(io.BytesIO(data[ZIP])) as z:
        names = [EXE, 'LICENSE', 'NOTICE.txt', 'THIRD-PARTY-NOTICES.txt']
        need(sorted(z.namelist()) == sorted(names) and sum(i.file_size for i in z.infolist()) <= 3 * MAX, 'unexpected binary ZIP members')
        need(z.read('LICENSE') == at(root, up, 'LICENSE') and z.read('NOTICE.txt') == at(root, ctl, 'maintenance/NOTICE.txt'), 'changed legal notice')
        exe, notice = z.read(EXE), z.read('THIRD-PARTY-NOTICES.txt')
    pe64(exe)
    need(hash256(exe) == binary, 'reviewed executable digest mismatch')
    expected = expected_manifest(root, ctl, up, patched_tree, exe, data)
    need(expected['patchSeries']['sha256'] == patch and canonical(expected) == m, 'manifest or patch provenance mismatch')
    if release:
        need(matches, 'default branch does not contain the exact corresponding source; integrate/review first')
        need(distribution(root, ctl, up, patch, notice), 'binary distribution review is not cleared for these exact inputs')
    return expected


def notices(assets_file, dotnet_root):
    a = json.loads(Path(assets_file).read_text(encoding='utf-8-sig'))
    caches = [Path(s).resolve() for s in a['packageFolders']]
    packages = {v['path'] for v in a['libraries'].values() if v['type'] == 'package'}
    # Runtime/host/AOT packs may be downloadDependencies, not normal libraries.
    for framework in a.get('project', {}).get('frameworks', {}).values():
        for d in framework.get('downloadDependencies', []):
            m = re.fullmatch(r'\[([^,\]]+)(?:,\s*([^,\]]+))?\]', d['version'])
            need(m and (not m[2] or m[1] == m[2]), 'unresolved SDK package version')
            packages.add(d['name'].lower() + '/' + m[1].lower())
    lines = ['DepotDownloader: dependency and toolchain notices', 'Includes build-time packages as well as linked components.', '']
    texts = {}
    def add_notice(p):
        b = p.read_bytes()
        need(len(b) < 2 * 1024**2 and b'\0' not in b[:80], 'invalid package notice')
        t = b.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n').strip()
        key = hash256(t.encode())
        texts[key] = t
        return key
    for rel in sorted(packages, key=str.casefold):
        need(re.fullmatch(r'[\w.+-]+/[\w.+-]+', rel), 'unexpected package path')
        candidates = [r / rel for r in caches] + [Path(dotnet_root) / 'packs' / rel]
        path = next((r for r in candidates if r.is_dir()), None)
        need(path is not None, 'missing package metadata: ' + rel)
        schemas = list(path.glob('*.nuspec'))
        if not schemas:
            # SDK preinstalled packs can lack a NuGet manifest; the public package
            # identity plus local toolchain notices are still recorded for review.
            lines += [rel, 'Installed SDK pack; see toolchain notices below.', '']
            continue
        need(len(schemas) == 1, 'ambiguous package metadata')
        meta = ET.parse(schemas[0]).getroot().find('{*}metadata')
        def get(name):
            node = meta.find('{*}' + name)
            return (node.text or '').strip() if node is not None else ''
        report = [rel, 'Authors: ' + get('authors'), 'Copyright: ' + get('copyright')]
        lic = meta.find('{*}license')
        lictext = (lic.text or '').strip() if lic is not None else ''
        report += ['License: ' + (lictext or get('licenseUrl') or 'Review package license independently.')]
        rep = meta.find('{*}repository')
        if rep is not None:
            report += ['Source: ' + rep.get('url', '') + ' ' + rep.get('commit', '')]
        names = set()
        if lic is not None and lic.get('type') == 'file':
            doc = (path / lictext).resolve()
            need(path.resolve() in doc.parents and doc.is_file(), 'missing supplied license file')
            names.add(doc)
        for x in path.rglob('*'):
            if x.is_file() and re.match(r'(?i)^(licen[cs]e|notice|copying|third[-_ ]?party[-_ ]?notices)(\.[a-z]+)?$', x.name):
                names.add(x.resolve())
        for doc in sorted(names, key=lambda x: x.relative_to(path).as_posix().casefold()):
            report.append('Notice text SHA256: ' + add_notice(doc))
        lines += report + ['']
    toolchain = [p for p in Path(dotnet_root).iterdir() if p.is_file() and p.name.lower() in ('thirdpartynotices.txt', 'third-party-notices.txt', 'license.txt')]
    need(toolchain, 'SDK license notices not found')
    for p in sorted(toolchain, key=lambda x:x.name.casefold()):
        lines += ['.NET SDK notice: ' + p.name.casefold() + ' ' + add_notice(p)]
    for key in sorted(texts):
        lines += ['', '----- ' + key + ' -----', texts[key]]
    return ('\n'.join(lines) + '\n').encode('utf-8')


def output(k, v):
    v = str(v)
    need('\n' not in v and '\r' not in v, 'invalid output')
    if os.getenv('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8', newline='\n') as f:
            print(f'{k}={v}', file=f)
    else:
        print(f'{k}={v}')


def probe(argv, cwd):
    r = command(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    need(r.stderr == b'' and r.stdout in ((CAP_TEXT+'\n').encode(), (CAP_TEXT+'\r\n').encode()), 'offline capability contract changed')


def build(root, dest, out, up, patch):
    import shutil
    tree_id = prepare(root, dest, up, patch)
    ctl = oid(root, 'HEAD')
    _, _, sdk = series(root, ctl)
    sdkdir = out.parent / 'sdk-selection'
    sdkdir.mkdir()
    (sdkdir / 'global.json').write_bytes(canonical({'sdk': {'version':sdk,'rollForward':'disable'}}))
    dotnet = shutil.which('dotnet')
    need(dotnet and command([dotnet, '--version'], cwd=sdkdir, stdout=subprocess.PIPE).stdout.decode().strip() == sdk, 'exact SDK unavailable')
    sdks = command([dotnet, '--list-sdks'], cwd=sdkdir, stdout=subprocess.PIPE).stdout.decode()
    found = re.search(r'^' + re.escape(sdk) + r' \[([^\]\r\n]+)\]', sdks, flags=re.M)
    need(found, 'exact SDK root unavailable')
    test = dest / 'tests/WorkshopBatch.Tests/WorkshopBatch.Tests.csproj'
    project = dest / 'DepotDownloader/DepotDownloader.csproj'
    config = root / 'maintenance/NuGet.Config'
    command([dotnet, 'restore', test, '--configfile', config], cwd=sdkdir)
    command([dotnet, 'build', test, '--no-restore', '-c', 'Release', '-p:ContinuousIntegrationBuild=true'], cwd=sdkdir)
    command([dotnet, 'run', '--project', test, '--no-build', '--no-restore', '-c', 'Release'], cwd=sdkdir)
    publish = out.parent / 'published'
    args = ['-r', 'win-x64', '-p:PublishAot=true', '-p:ContinuousIntegrationBuild=true', '-p:EnableSourceLink=false',
            '-p:PublishRepositoryUrl=false', '-p:SourceRevisionId='+tree_id, '-p:DebugType=none', '-p:DebugSymbols=false']
    command([dotnet, 'restore', project, '--configfile', config, *args], cwd=sdkdir)
    command([dotnet, 'publish', project, '--no-restore', '-c', 'Release', '-o', publish, *args], cwd=sdkdir)
    note = notices(dest / 'DepotDownloader/obj/project.assets.json', Path(found[1]).parent)
    exe = (publish / EXE).read_bytes()
    manifest, matches, cleared = package(root, out, up, tree_id, exe, note)
    with tempfile.TemporaryDirectory() as td:
        # Test the executable taken back out of the deliverable, not the source DLL.
        with zipfile.ZipFile(out / ZIP) as z:
            packed = z.read(EXE)
        need(packed == exe, 'packaged executable mismatch')
        exact = Path(td) / EXE
        exact.write_bytes(packed)
        probe([exact, '--capabilities'], td)
    archive = manifest['assets'][ZIP]['sha256']
    verify(root, out, up, patch, hash256(exe), archive, tree_id, release=False)
    print('Upstream:', up, '\nSeries:', patch, '\nExecutable SHA256:', hash256(exe), '\nArchive SHA256:', archive,
          '\nNotices SHA256:', hash256(note), '\nControl/source match:', matches, '\nDistribution review:', 'cleared' if cleared else 'pending (no binary artifact)')
    output('upload', str(cleared and matches).lower())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode', choices=('build','source','verify','select'))
    args = p.parse_args()
    root = Path(__file__).resolve().parent.parent
    ctl = oid(root, 'HEAD')
    patch, accepted, _ = series(root, ctl)
    if args.mode == 'select':
        from github_ci import seen, scope
        scope(ctl)
        up = latest(root)
        manual = os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch'
        run = manual or (up != accepted and not seen(ctl, up))
        policy = json.loads(at(root, ctl, 'maintenance/distribution.json'))
        may_upload = (policy.get('decision') == 'reviewed' and policy.get('upstreamCommit') == up and
                      policy.get('patchSeriesSha256') == patch['sha256'])
        output('may_upload', str(may_upload).lower())
        output('sdk', series(root, ctl)[2])
        output('upstream', up)
        output('series', patch['sha256'])
        output('build', str(run).lower())
        return
    up = checked_sha(os.environ['UPSTREAM_COMMIT'])
    series_hash = checked_sha(os.environ['PATCH_SERIES_SHA256'], 64)
    parent = Path(os.environ.get('RUNNER_TEMP') or tempfile.gettempdir()).resolve()
    dest = parent / 'depot-patched'
    out = Path(os.getenv('CANDIDATE_DIR', str(parent / 'depot-assets')))
    if args.mode == 'build':
        build(root, dest, out, up, series_hash)
        return
    tree_id = prepare(root, dest, up, series_hash)
    if args.mode == 'source':
        data, matches = source(root, ctl, up, tree_id)
        need(matches, 'integrate exact product source into the control revision first')
        need(not out.exists(), 'source output already exists')
        out.mkdir(parents=True)
        (out/SOURCE).write_bytes(data)
        (out/'SHA256SUMS').write_bytes(sums({SOURCE:data}))
        print('Source SHA256:',hash256(data))
        return
    m = verify(root, out, up, series_hash, os.environ['EXECUTABLE_SHA256'], os.environ['ARCHIVE_SHA256'], tree_id)
    output('tag', m['tag'])
    output('manifest', hash256((out/'manifest.json').read_bytes()))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
