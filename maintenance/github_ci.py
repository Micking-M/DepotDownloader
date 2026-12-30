# Added by Maintenance Contributors on 2026-12-30. See LICENSE.
"""Same-repository GitHub API operations; only 'publish' can write."""
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

from candidate import ASSETS, ZIP, SOURCE, MAX, checked_sha, hash256, need, output, sums, tag


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def repo():
    r = os.environ['GITHUB_REPOSITORY']
    need(re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', r) and r.lower() != 'steamre/depotdownloader', 'public fork required')
    return r


def api(path='', *, method='GET', obj=None, payload=None, mime='application/json', upload=False, missing=False):
    need(not path or (path.startswith('/') and not path.startswith('//') and '..' not in path), 'invalid endpoint')
    domain = 'uploads.github.com' if upload else 'api.github.com'
    url = f'https://{domain}/repos/{repo()}{path}'
    headers = {'User-Agent': 'DepotDownloader-maintenance', 'Accept': 'application/vnd.github+json',
               'X-GitHub-Api-Version':'2022-11-28', 'Authorization': 'Bearer ' + os.environ['GH_TOKEN']}
    if obj is not None:
        payload = json.dumps(obj).encode()
    if payload is not None:
        headers['Content-Type'] = mime
    try:
        with build_opener(NoRedirect()).open(Request(url, data=payload, headers=headers, method=method), timeout=90) as r:
            return json.load(r)
    except HTTPError as e:
        if missing and e.code == 404:
            return None
        raise RuntimeError(f'GitHub rejected the {method} operation (HTTP {e.code}); nothing will be overwritten') from None


def scope(control):
    data = api()
    need(data.get('fork') is True and data.get('visibility') == 'public' and
         data.get('source', {}).get('full_name','').lower() == 'steamre/depotdownloader', 'public DepotDownloader fork required')
    branch = data['default_branch']
    need(os.environ.get('GITHUB_REF') == 'refs/heads/' + branch and os.environ.get('GITHUB_SHA') == checked_sha(control),
         'workflow must use the default branch and control revision')
    head = api('/git/ref/heads/' + quote(branch, safe='/'))['object']
    need(head['type'] == 'commit' and head['sha'] == control, 'default branch moved; review again')
    return branch


def seen(control, upstream):
    q = urlencode({'status':'success','head_sha':control,'branch':os.environ['GITHUB_REF_NAME'],'per_page':32})
    runs = api('/actions/workflows/depot-candidate.yml/runs?' + q)['workflow_runs']
    for run in runs:
        if run['head_sha'] != control:
            continue
        if any(j['name'] == 'Build ' + upstream and j.get('conclusion') == 'success' for j in
               api(f"/actions/runs/{int(run['id'])}/jobs?filter=latest&per_page=100")['jobs']):
            return True
    return False


def valid_run(candidate, control, branch):
    need(re.fullmatch('[1-9][0-9]{0,18}', candidate), 'invalid candidate run ID')
    run = api('/actions/runs/' + candidate)
    need(run.get('path') == '.github/workflows/depot-candidate.yml' and run.get('head_sha') == control and
         run.get('status') == 'completed' and run.get('conclusion') == 'success' and
         run.get('event') in ('schedule','workflow_dispatch') and run.get('head_branch') == branch and
         run.get('head_repository', {}).get('full_name','').lower() == repo().lower(), 'candidate run provenance mismatch')
    coll = api('/actions/runs/' + candidate + '/artifacts?per_page=100')
    arts = coll['artifacts']
    need(coll['total_count'] == 1 and len(arts) == 1, 'expected one candidate artifact')
    a = arts[0]
    need(a['name'] == 'depotdownloader-candidate' and not a['expired'] and 0 < a['size_in_bytes'] <= MAX + 2*1024**2
         and isinstance(a['id'], int) and re.fullmatch(r'sha256:[0-9a-f]{64}', a.get('digest') or ''), 'artifact unavailable or invalid')
    return str(a['id'])


def publish(folder, manifest_digest, tag_name, control):
    # The read-only job checked exact source bytes, binary and distribution clearance.
    # The write-token job never executes candidate content. Re-bind bytes after transferring them.
    branch = scope(control)
    need(os.environ['GITHUB_EVENT_NAME'] == 'workflow_dispatch' and os.environ.get('PUBLISH_CONFIRM') == 'true', 'explicit manual publish required')
    need(valid_run(os.environ['CANDIDATE_RUN_ID'], control, branch) == os.environ['ARTIFACT_ID'], 'artifact ID changed')
    need(folder.is_dir() and {x.name for x in folder.iterdir()} == ASSETS and
         all(f.is_file() and not f.is_symlink() for f in folder.iterdir()) and sum(f.stat().st_size for f in folder.iterdir()) <= MAX,
         'unexpected or oversized release files')
    contents = {n:(folder/n).read_bytes() for n in ASSETS}
    need(hash256(contents['manifest.json']) == checked_sha(manifest_digest,64), 'verified manifest changed')
    need(contents['SHA256SUMS'] == sums({k:v for k,v in contents.items() if k!='SHA256SUMS'}), 'checksum file changed')
    m = json.loads(contents['manifest.json'])
    for n in (ZIP, SOURCE):
        need(m['assets'][n] == {'size':len(contents[n]),'sha256':hash256(contents[n])}, 'verified asset changed')
    want = tag(os.environ['UPSTREAM_COMMIT'], os.environ['PATCH_SERIES_SHA256'], os.environ['EXECUTABLE_SHA256'])
    need(m['tag'] == want == tag_name and m['build']['controlCommit'] == control and
         m['assets'][ZIP]['sha256'] == checked_sha(os.environ['ARCHIVE_SHA256'],64), 'publication input mismatch')
    # Git ref creation alone is atomic. Existing tags/releases are never replaced or edited.
    need(api('/git/ref/tags/' + want, missing=True) is None and api('/releases/tags/' + want, missing=True) is None, 'tag or release already exists')
    ref = api('/git/refs', method='POST', obj={'ref':'refs/tags/'+want,'sha':control})
    need(ref['object']['sha'] == control, 'tag target mismatch')
    body = ('Independently maintained DepotDownloader build. The modified source and license notices accompany the binary.\n\n'
            f"Upstream commit: {m['upstream']['commit']}\nPatch series SHA256: {m['patchSeries']['sha256']}\nExecutable SHA256: {m['executable']['sha256']}\n")
    release = api('/releases', method='POST', obj={'tag_name':want,'target_commitish':control,'name':want,'draft':True,
                                                   'prerelease':False,'make_latest':'false','body':body})
    need(release.get('draft') is True and release['tag_name']==want, 'draft release not created')
    rid = int(release['id'])
    def asset(x):
        n = x['name']
        need(n in ASSETS and x['state']=='uploaded' and x['digest']=='sha256:'+hash256(contents[n]) and x['size']==len(contents[n]),
             'remote asset digest or size mismatch; leave the draft for inspection')
    for n in sorted(contents):
        asset(api(f'/releases/{rid}/assets?'+urlencode({'name':n}), method='POST', upload=True, payload=contents[n],
                  mime='application/zip' if n.endswith('.zip') else 'application/json' if n.endswith('.json') else 'text/plain'))
    live = api(f'/releases/{rid}/assets?per_page=100')
    need(len(live)==len(ASSETS) and {v['name'] for v in live}==ASSETS, 'draft asset set mismatch')
    for v in live:
        asset(v)
    scope(control)
    need(api('/git/ref/tags/'+want)['object']['sha']==control, 'tag moved before publication')
    done = api(f'/releases/{rid}', method='PATCH', obj={'draft':False,'make_latest':'false'})
    need(done.get('draft') is False and done['tag_name']==want and done['id']==rid, 'publication not confirmed')
    print('Published', want)


def main():
    control = checked_sha(os.environ['GITHUB_SHA'])
    if sys.argv[1:] == ['artifact']:
        for k, n in [('UPSTREAM_COMMIT',40),('PATCH_SERIES_SHA256',64),('EXECUTABLE_SHA256',64),('ARCHIVE_SHA256',64)]:
            checked_sha(os.environ[k], n)
        output('artifact',valid_run(os.environ['CANDIDATE_RUN_ID'],control,scope(control)))
    elif sys.argv[1:] == ['publish']:
        publish(Path(os.environ['CANDIDATE_DIR']), os.environ['VERIFIED_MANIFEST'], os.environ['VERIFIED_TAG'], control)
    else:
        raise ValueError('expected artifact or publish')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        sys.exit(str(exc))
