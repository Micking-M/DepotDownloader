# Added by Maintenance Contributors on 2026-12-30. See LICENSE.
"""Build a private, self-contained Windows x64 managed evaluation from source.

This helper never publishes. The normal NativeAOT candidate/release contract
and its fail-closed distribution policy are deliberately unchanged.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from candidate import CAP_TEXT, EXE, canonical, command, file_info, hash256, need, notices, pe64, probe, zip_bytes


ROOT = Path(__file__).resolve().parent.parent
SDK = json.loads((ROOT/'maintenance/series.json').read_text(encoding='utf-8'))['sdk']
RID = 'win-x64'
PROFILE = ['-r',RID,'-p:SelfContained=true','-p:PublishAot=false','-p:PublishSingleFile=false',
           '-p:PublishTrimmed=false','-p:PublishReadyToRun=false','-p:ContinuousIntegrationBuild=true',
           '-p:EnableSourceLink=false','-p:PublishRepositoryUrl=false','-p:DebugType=none','-p:DebugSymbols=false']


def package_inventory(assets_file, cache):
    """Record restored products/packages by content identity and source reference.

    Source metadata is not a downloaded corresponding source grant. Missing
    upstream commits remain explicitly null; do not present it as clearance.
    """
    graph=json.loads(assets_file.read_text(encoding='utf-8-sig'))
    key=next((k for k in graph['targets'] if k.endswith('/'+RID)),None)
    need(key is not None,'Windows x64 target was not restored')
    target=graph['targets'][key]
    records={}
    package_paths={k:v['path'] for k,v in graph['libraries'].items() if v.get('type')=='package'}
    for framework in graph.get('project',{}).get('frameworks',{}).values():
        for dep in framework.get('downloadDependencies',[]):
            m=re.fullmatch(r'\[([^,\]]+)(?:,\s*([^,\]]+))?\]',dep['version'])
            need(m is not None and (m[2] is None or m[2]==m[1]),'unresolved runtime-pack version')
            ident=dep['name']+'/'+m[1]
            package_paths.setdefault(ident,ident.lower())
    for ident,rel in sorted(package_paths.items(),key=lambda x:x[0].casefold()):
        need(re.fullmatch(r'[\w.+-]+/[\w.+-]+',rel),'unsafe package identity')
        folder=cache/rel
        nupkgs=list(folder.glob('*.nupkg'))
        need(len(nupkgs)==1,'expected exactly one verified package archive: '+ident)
        package=nupkgs[0]
        raw=package.read_bytes()
        sha512=base64.b64encode(hashlib.sha512(raw).digest()).decode('ascii')
        sumfiles=list(folder.glob('*.nupkg.sha512'))
        need(len(sumfiles)==1 and sumfiles[0].read_text(encoding='utf-8').strip()==sha512,'package hash mismatch: '+ident)
        # NuGet contentHash can omit the repository signature; it is not
        # necessarily the SHA512 of the exact .nupkg archive bytes. Bind both.
        metadata=json.loads((folder/'.nupkg.metadata').read_text(encoding='utf-8-sig'))
        content_hash=metadata.get('contentHash')
        need(isinstance(content_hash,str) and len(base64.b64decode(content_hash,validate=True))==64,
             'missing NuGet content hash: '+ident)
        lib=graph['libraries'].get(ident,{})
        if lib.get('sha512'):
            need(lib['sha512']==content_hash,'restore graph content hash mismatch: '+ident)
        manifests=list(folder.glob('*.nuspec'))
        need(len(manifests)==1,'missing exact package metadata: '+ident)
        meta=ET.parse(manifests[0]).getroot().find('{*}metadata')
        rep=meta.find('{*}repository'); lic=meta.find('{*}license')
        source={'repository': (rep.get('url') or None) if rep is not None else None,
                'commit': (rep.get('commit') or None) if rep is not None else None}
        # Distinguish compile/runtime packages from downloaded runtime packs and
        # analyzer-only packages; none of these labels is a legal finding.
        t=target.get(ident,{})
        runtime=bool(t.get('runtime') or t.get('runtimeTargets') or t.get('native'))
        records[ident]={'sha512':sha512,'sha256':hash256(raw),'nugetContentHash':content_hash,'source':source,
                        'license':{'type':lic.get('type'),'value':(lic.text or '').strip()} if lic is not None else None,
                        'runtimeAssets':runtime,'downloadedPack':ident not in graph['libraries']}
    return {'schemaVersion':1,'target':RID,'packages':records}


def copy_source(root,dest):
    selected=['DepotDownloader','tests','Icon','maintenance','global.json','LICENSE','README.md','.editorconfig','.gitattributes','DepotDownloader.sln']
    entries={}
    for base in selected:
        p=root/base
        need(p.exists() and not p.is_symlink(),'missing or unsafe source: '+base)
        members=[p] if p.is_file() else sorted(p.rglob('*'))
        for x in members:
            rel=x.relative_to(root)
            if any(q in ('bin','obj','__pycache__','.git') for q in rel.parts) or x.suffix=='.pyc':
                continue
            need(not x.is_symlink(),'symbolic link in source: '+rel.as_posix())
            if x.is_dir():
                continue
            need(x.is_file(),'nonregular source member')
            destfile=dest/rel
            destfile.parent.mkdir(parents=True,exist_ok=True)
            b=x.read_bytes(); destfile.write_bytes(b)
            entries[rel.as_posix()]=file_info(b)
    return entries


def verify_layout(output):
    mandatory={EXE,'DepotDownloader.dll','DepotDownloader.runtimeconfig.json','DepotDownloader.deps.json',
               'hostfxr.dll','hostpolicy.dll','coreclr.dll','System.Private.CoreLib.dll','QRCoder.dll',
               'SteamKit2.dll','protobuf-net.Core.dll','protobuf-net.dll','ZstdSharp.dll','LICENSE'}
    paths={p.name for p in output.iterdir()}
    need(mandatory<=paths,'self-contained managed package missing expected components')
    need(all(p.is_file() and not p.is_symlink() for p in output.iterdir()),'unexpected publish output')
    pe64((output/EXE).read_bytes())
    runtime=json.loads((output/'DepotDownloader.runtimeconfig.json').read_text(encoding='utf-8'))['runtimeOptions']
    need(runtime.get('includedFrameworks') and not runtime.get('framework') and not runtime.get('frameworks'),
         'standalone app unexpectedly needs machine-wide runtime')
    return runtime['includedFrameworks']


def build(output, dotnet):
    output=output.resolve()
    need(not output.exists(),'provide a new, private output directory')
    need(not any(output.is_relative_to(ROOT/n) for n in ('DepotDownloader','tests','Icon','maintenance')),
         'output must not be placed inside a copied source subtree')
    output.mkdir(parents=True)
    scratch=output/'work';scratch.mkdir()
    source=scratch/'source'
    sources=copy_source(ROOT,source)
    config=source/'maintenance/NuGet.Config'
    select=scratch/'sdk';select.mkdir()
    (select/'global.json').write_bytes(canonical({'sdk':{'version':SDK,'rollForward':'disable'}}))
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(('NUGET_CREDENTIALPROVIDER_', 'VSS_NUGET_', 'ARTIFACTS_CREDENTIALPROVIDER_')) and k.upper() not in ('NUGET_PLUGIN_PATHS','NUGET_NETCORE_PLUGIN_PATHS','NUGET_NETFX_PLUGIN_PATHS')}
    env.update({'DOTNET_CLI_HOME':str(scratch/'dotnet-home'),'NUGET_PACKAGES':str(scratch/'packages'),
         'DOTNET_CLI_TELEMETRY_OPTOUT':'1','DOTNET_NOLOGO':'1','MSBUILDDISABLENODEREUSE':'1', 'NUGET_HTTP_CACHE_PATH':str(scratch/'http-cache'),
         'NUGET_PLUGINS_CACHE_PATH':str(scratch/'plugins-cache'),'NUGET_SCRATCH':str(scratch/'nuget-scratch')})
    # No credential, account or signed-in source is required. NuGet.Config
    # restricts package sources to the official public source.
    need(command([dotnet,'--version'],cwd=select,env=env,stdout=subprocess.PIPE).stdout.decode().strip()==SDK,'exact SDK unavailable')
    sdks=command([dotnet,'--list-sdks'],cwd=select,env=env,stdout=subprocess.PIPE).stdout.decode()
    installed=re.search(r'^'+re.escape(SDK)+r' \[([^\]\r\n]+)\]',sdks,re.M)
    need(installed is not None,'exact SDK directory unavailable')
    test=source/'tests/WorkshopBatch.Tests/WorkshopBatch.Tests.csproj'
    project=source/'DepotDownloader/DepotDownloader.csproj'
    artifact=output/'evaluation'
    def run(*args):
        return command([dotnet,*args],cwd=select,env=env)
    run('restore',test,'--configfile',config)
    run('build',test,'-c','Release','--no-restore','-p:ContinuousIntegrationBuild=true')
    run('run','--project',test,'--no-build','--no-restore','-c','Release')
    run('restore',project,'--configfile',config,*PROFILE)
    run('publish',project,'-c','Release','--no-restore','-o',artifact,*PROFILE)
    included=verify_layout(artifact)
    graph=source/'DepotDownloader/obj/project.assets.json'
    inventory=package_inventory(graph,scratch/'packages')
    note=notices(graph,Path(installed[1]).parent)
    (artifact/'NOTICE.txt').write_bytes((source/'maintenance/NOTICE.txt').read_bytes())
    (artifact/'THIRD-PARTY-NOTICES.txt').write_bytes(note)
    (artifact/'DEPENDENCIES.json').write_bytes(canonical(inventory))
    # The separately replaceable apphost cannot have a meaningful standalone
    # payload hash without the complete companion DLL/asset set.
    files={p.name:file_info(p.read_bytes()) for p in sorted(artifact.iterdir())}
    local={'schemaVersion':1,'name':'DepotDownloader','profile':'private-managed-self-contained',
           'runtime':RID,'sdk':SDK,'includedFrameworks':included,'sourceFiles':sources,'files':files,
           'windowsExeTested':os.name=='nt','distribution':'not-cleared'}
    if os.name=='nt':
        probe([artifact/EXE,'--capabilities'],artifact)
    else:
        # A Windows apphost cannot run here. Execute only the actual published
        # managed assembly using the installed host and the portable runtime config.
        portable=source/'DepotDownloader/bin/Release/net10.0'
        probe([dotnet,'exec','--runtimeconfig',portable/'DepotDownloader.runtimeconfig.json',
               '--depsfile',portable/'DepotDownloader.deps.json',artifact/'DepotDownloader.dll','--capabilities'],artifact)
    (artifact/'LOCAL-BUILD.json').write_bytes(canonical(local))
    a=output/'DepotDownloader-win-x64-managed-local.zip'
    a.write_bytes(zip_bytes({p.name:p.read_bytes() for p in artifact.iterdir()},compress=True))
    (output/'SHA256SUMS').write_text(f'{hash256(a.read_bytes())}  {a.name}\n',encoding='ascii',newline='\n')
    print('Local-only package:',a.name,'(not a public Release asset)')
    print('The Windows apphost was'+('' if os.name=='nt' else ' not')+' executed. Redistribution review is not cleared.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('output',type=Path)
    p.add_argument('--dotnet',default='dotnet')
    args=p.parse_args()
    dotnet=shutil.which(args.dotnet)
    need(dotnet is not None,'install or select the documented SDK in an isolated location')
    build(args.output,Path(dotnet).resolve())


if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError,subprocess.SubprocessError) as e:
        sys.exit(str(e))
