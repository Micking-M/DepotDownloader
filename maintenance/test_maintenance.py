# Added by Maintenance Contributors on 2026-12-30. See LICENSE.
"""Offline contracts. All repository writes happen in a temporary clone; GitHub is mocked."""
import copy
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import io

import candidate as c
import github_ci as gh


def pe():
    b = bytearray(512)
    b[:2] = b'MZ'
    b[60:64] = (128).to_bytes(4, 'little')
    b[128:134] = b'PE\0\0d\x86'
    b[152:154] = b'\x0b\x02'
    return bytes(b)


class Maintenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)/'checkout'
        original = Path(c.__file__).resolve().parent.parent
        cls.control = c.oid(original,'HEAD')
        c.command(['git','clone','--quiet','--no-checkout','--local',original,cls.root])
        c.git(cls.root,'checkout','--quiet','--detach',cls.control)
        c.git(cls.root,'config','user.name','Fixture')
        c.git(cls.root,'config','user.email','fixture@example.invalid')
        cls.series, _, _ = c.series(cls.root,cls.control)
        cls.up = cls.series['baseCommit']
        cls.dest = Path(cls.temp.name)/'source-worktree'
        cls.tree = c.prepare(cls.root,cls.dest,cls.up,cls.series['sha256'],network=False)
        cls.notice = b'Offline fixture notice. Not distributable.\n'
        cls.exe = pe()
        cls.folder = Path(cls.temp.name)/'assets'
        cls.m, cls.matches, cls.cleared = c.package(cls.root,cls.folder,cls.up,cls.tree,cls.exe,cls.notice)

    def verify(self, folder=None, **change):
        args = dict(root=self.root,folder=folder or self.folder,up=self.up,patch=self.series['sha256'],binary=c.hash256(self.exe),
                    archive=self.m['assets'][c.ZIP]['sha256'],patched_tree=self.tree,release=False)
        return c.verify(**{**args,**change})

    def delta(self, parent, name, data):
        p=Path(self.temp.name)/('delta-'+next(tempfile._get_candidate_names()))
        c.git(self.root,'worktree','add','--quiet','--detach',p,parent)
        (p/name).parent.mkdir(parents=True,exist_ok=True)
        (p/name).write_bytes(data)
        c.git(p,'add','--',name)
        c.git(p,'commit','--quiet','-m','Fixture')
        return c.oid(p,'HEAD')

    def test_baseline_replays_exact_feature_and_default_tree(self):
        self.assertEqual(self.tree,c.oid(self.root,self.series['commits'][-1]+'^{tree}'))
        # The baseline fixture is normally directly integrated. For later
        # adopted upstreams, compare the returned equality with the Git map.
        combined, same = c.composed(self.root,self.control,self.up,self.tree)
        self.assertEqual(same, combined == c.tree(self.root,self.control))
        self.assertEqual(self.verify(), self.m)

    def test_all_source_bytes_and_metadata_are_reproducible(self):
        a, _ = c.source(self.root,self.control,self.up,self.tree)
        self.assertEqual(a,(self.folder/c.SOURCE).read_bytes())
        with zipfile.ZipFile(io.BytesIO(a)) as z:
            self.assertEqual(z.read('LICENSE'),c.at(self.root,self.up,'LICENSE'))
            self.assertIn('maintenance/candidate.py',z.namelist())
            self.assertTrue(all(i.date_time==(1980,1,1,0,0,0) and not i.filename.startswith('.git/') for i in z.infolist()))
        self.assertEqual(c.zip_bytes({'b':b'2','a':b'1'}), c.zip_bytes({'a':b'1','b':b'2'}))

    def test_future_nonconflicting_upstream_builds_but_cannot_promote(self):
        newer=self.delta(self.up,'fixture.txt',b'upstream-owned test input')
        result=c.prepare(self.root,Path(self.temp.name)/'forward',newer,self.series['sha256'],network=False)
        combined,matches=c.composed(self.root,self.control,newer,result)
        self.assertIn('fixture.txt',combined)
        self.assertFalse(matches)

    def test_conflicting_changes_stop(self):
        newer=self.delta(self.up,'DepotDownloader/Program.cs',b'// unrelated replacement for conflict fixture\n')
        with self.assertRaises(subprocess.CalledProcessError):
            c.prepare(self.root,Path(self.temp.name)/'conflict',newer,self.series['sha256'],network=False)

    def test_duplicate_already_integrated_patch_stops(self):
        with self.assertRaisesRegex(ValueError,'empty replay'):
            c.prepare(self.root,Path(self.temp.name)/'empty',self.series['commits'][-1],self.series['sha256'],network=False)

    def test_changed_unknown_upstream_workflow_requires_review(self):
        newer=self.delta(self.up,'.github/workflows/fixture.yml',b'name: fixture\n')
        with self.assertRaisesRegex(ValueError,'guard review'):
            c.prepare(self.root,Path(self.temp.name)/'unknown',newer,self.series['sha256'],network=False)

    def test_inherited_guard_cannot_be_dropped(self):
        bad=self.delta(self.control,'.github/workflows/winget.yml',c.at(self.root,self.up,'.github/workflows/winget.yml'))
        with self.assertRaisesRegex(ValueError,'guard'):
            c.composed(self.root,bad,self.up,self.tree)

    def test_unsafe_patch_inputs_denied(self):
        with self.assertRaisesRegex(ValueError,'series digest'):
            c.prepare(self.root,Path(self.temp.name)/'wrong',self.up,'0'*64,network=False)
        for s in ('main','a\n'*20,'A'*40,'a'*39):
            with self.assertRaises(ValueError):
                c.checked_sha(s)
        with self.assertRaises(ValueError):
            c.pe64(b'MZ' + bytes(300))

    def test_hash_review_is_independent_of_supplied_manifest(self):
        for args in ({'archive':'0'*64},{'binary':'0'*64},{'patch':'0'*64}):
            with self.subTest(args=args),self.assertRaises(ValueError):
                self.verify(**args)

    def test_unlisted_asset_rejected(self):
        import shutil
        p=Path(self.temp.name)/'bad-extra'
        shutil.copytree(self.folder,p)
        (p/'other.txt').write_bytes(b'o')
        with self.assertRaisesRegex(ValueError,'file list'):
            self.verify(p)

    def test_recomputed_checksums_do_not_fix_substituted_source(self):
        import shutil
        p=Path(self.temp.name)/'bad-source'
        shutil.copytree(self.folder,p)
        (p/c.SOURCE).write_bytes(b'other source')
        (p/'SHA256SUMS').write_bytes(c.sums({n:(p/n).read_bytes() for n in c.ASSETS if n!='SHA256SUMS'}))
        with self.assertRaisesRegex(ValueError,'corresponding source'):
            self.verify(p)

    def test_extra_inner_members_are_denied_even_with_correct_archive_hash(self):
        import shutil
        p=Path(self.temp.name)/'bad-zip'; shutil.copytree(self.folder,p)
        with zipfile.ZipFile(p/c.ZIP,'a') as z:
            z.writestr('../extra',b'fixture')
        (p/'SHA256SUMS').write_bytes(c.sums({n:(p/n).read_bytes() for n in c.ASSETS if n!='SHA256SUMS'}))
        with self.assertRaisesRegex(ValueError,'members'):
            self.verify(p,archive=c.hash256((p/c.ZIP).read_bytes()))

    def test_pending_distribution_cannot_be_published(self):
        policy={'schemaVersion':1,'decision':'pending','upstreamCommit':None,'patchSeriesSha256':None,'noticesSha256':None,'materials':{}}
        real=c.at
        with patch.object(c,'at',side_effect=lambda root,ref,path: c.canonical(policy) if path=='maintenance/distribution.json' else real(root,ref,path)):
            self.assertFalse(c.distribution(self.root,self.control,self.up,self.series['sha256'],self.notice))
            with self.assertRaises(ValueError):
                self.verify(release=True)

    def test_distribution_approval_binds_notice_inputs_and_actual_material_bytes(self):
        notes={'maintenance/distribution/BASIS.md':b'Non-publishable test assessment only.','maintenance/distribution/RELINK.md':b'Non-publishable test relinking inspection.'}
        p={'schemaVersion':1,'decision':'reviewed','upstreamCommit':self.up,'patchSeriesSha256':self.series['sha256'],
           'noticesSha256':c.hash256(self.notice),'materials':{n:c.hash256(b) for n,b in notes.items()}}
        with patch.object(c,'at',side_effect=lambda root,ref,path:c.canonical(p) if path=='maintenance/distribution.json' else notes[path]):
            self.assertTrue(c.distribution(self.root,self.control,self.up,self.series['sha256'],self.notice))
            self.assertFalse(c.distribution(self.root,self.control,self.up,self.series['sha256'],self.notice+b'!'))
            notes['maintenance/distribution/RELINK.md']+=b'!'
            with self.assertRaisesRegex(ValueError,'material'):
                c.distribution(self.root,self.control,self.up,self.series['sha256'],self.notice)

    def test_probe_requires_exact_one_line_and_no_stderr(self):
        import sys
        with tempfile.TemporaryDirectory() as td:
            c.probe([sys.executable,'-c','print('+repr(c.CAP_TEXT)+')'],td)
            with self.assertRaises(ValueError):
                c.probe([sys.executable,'-c','print('+repr(c.CAP_TEXT)+'); print("other")'],td)
            with self.assertRaises(ValueError):
                c.probe([sys.executable,'-c','import sys; print('+repr(c.CAP_TEXT)+'); print("other", file=sys.stderr)'],td)

    def test_same_fork_candidate_provenance_and_expiry(self):
        run={'path':'.github/workflows/depot-candidate.yml','status':'completed','conclusion':'success','event':'workflow_dispatch',
             'head_sha':self.control,'head_branch':'main','head_repository':{'full_name':'example/DepotDownloader'}}
        a={'total_count':1,'artifacts':[{'id':21,'name':'depotdownloader-candidate','expired':False,'size_in_bytes':17,'digest':'sha256:'+'0'*64}]}
        with patch.dict(os.environ,{'GITHUB_REPOSITORY':'example/DepotDownloader'}):
            with patch.object(gh,'api',side_effect=[run,a]):
                self.assertEqual(gh.valid_run('12',self.control,'main'),'21')
            for mutate in ({'event':'pull_request'},{'head_sha':'0'*40},{'path':'.github/workflows/other.yml'},
                           {'head_repository':{'full_name':'other/DepotDownloader'}},{'conclusion':'failure'}):
                with self.subTest(mutate=mutate),patch.object(gh,'api',return_value={**run,**mutate}),self.assertRaises(ValueError):
                    gh.valid_run('12',self.control,'main')
            expired=copy.deepcopy(a);expired['artifacts'][0]['expired']=True
            with patch.object(gh,'api',side_effect=[run,expired]),self.assertRaises(ValueError):
                gh.valid_run('12',self.control,'main')

    def test_seen_only_successful_exact_candidate_job(self):
        jobs={'jobs':[{'name':'Build '+self.up,'conclusion':'success'}]}
        with patch.dict(os.environ,{'GITHUB_REF_NAME':'main'}):
            with patch.object(gh,'api',side_effect=[{'workflow_runs':[{'head_sha':self.control,'id':12}]},jobs]):
                self.assertTrue(gh.seen(self.control,self.up))
            jobs['jobs'][0]['conclusion']='skipped'
            with patch.object(gh,'api',side_effect=[{'workflow_runs':[{'head_sha':self.control,'id':12}]},jobs]):
                self.assertFalse(gh.seen(self.control,self.up))

    def test_public_original_private_or_wrong_default_branch_rejected(self):
        env={'GITHUB_REPOSITORY':'example/DepotDownloader','GITHUB_REF':'refs/heads/main','GITHUB_SHA':self.control}
        base={'fork':True,'visibility':'public','source':{'full_name':'SteamRE/DepotDownloader'},'default_branch':'main'}
        with patch.dict(os.environ,env):
            for change in ({'fork':False},{'visibility':'private'},{'default_branch':'other'},{'source':{'full_name':'other/repo'}}):
                with patch.object(gh,'api',return_value={**base,**change}),self.assertRaises(ValueError):
                    gh.scope(self.control)
            with patch.object(gh,'api',side_effect=[base,{'object':{'sha':'0'*40,'type':'commit'}}]),self.assertRaises(ValueError):
                gh.scope(self.control)

    def test_manual_release_only_and_new_tag_no_overwrite(self):
        env={'GITHUB_REPOSITORY':'example/DepotDownloader','GITHUB_EVENT_NAME':'workflow_dispatch','PUBLISH_CONFIRM':'true',
             'CANDIDATE_RUN_ID':'12','ARTIFACT_ID':'21','UPSTREAM_COMMIT':self.up,'PATCH_SERIES_SHA256':self.series['sha256'],
             'EXECUTABLE_SHA256':c.hash256(self.exe),'ARCHIVE_SHA256':self.m['assets'][c.ZIP]['sha256']}
        manifest=c.hash256((self.folder/'manifest.json').read_bytes())
        tg=self.m['tag']
        for override in ({'GITHUB_EVENT_NAME':'schedule'},{'PUBLISH_CONFIRM':'false'}):
            with patch.dict(os.environ,{**env,**override}),patch.object(gh,'scope',return_value='main'),patch.object(gh,'api') as api,self.assertRaises(ValueError):
                gh.publish(self.folder,manifest,tg,self.control)
            api.assert_not_called()
        with patch.dict(os.environ,env),patch.object(gh,'scope',return_value='main'),patch.object(gh,'valid_run',return_value='21'),patch.object(gh,'api',return_value={'exists':True}) as api,self.assertRaisesRegex(ValueError,'already exists'):
            gh.publish(self.folder,manifest,tg,self.control)
        self.assertEqual(api.call_count,1)

    def test_mock_publish_upload_validation_before_visibility(self):
        env={'GITHUB_REPOSITORY':'example/DepotDownloader','GITHUB_EVENT_NAME':'workflow_dispatch','PUBLISH_CONFIRM':'true',
             'CANDIDATE_RUN_ID':'12','ARTIFACT_ID':'21','UPSTREAM_COMMIT':self.up,'PATCH_SERIES_SHA256':self.series['sha256'],
             'EXECUTABLE_SHA256':c.hash256(self.exe),'ARCHIVE_SHA256':self.m['assets'][c.ZIP]['sha256']}
        tg=self.m['tag']; manifest=c.hash256((self.folder/'manifest.json').read_bytes())
        for corrupt in (False,True):
            calls=[]; uploaded=[]
            def api(path='',**kw):
                method=kw.get('method','GET');calls.append((method,path))
                if kw.get('missing'):
                    return None
                if path=='/git/refs':
                    self.assertEqual(kw['obj'],{'ref':'refs/tags/'+tg,'sha':self.control});return {'object':{'sha':self.control}}
                if path=='/releases':
                    self.assertTrue(kw['obj']['draft']);return {'id':4,'tag_name':tg,'draft':True}
                if method=='POST' and '/assets?' in path:
                    n=path.split('name=',1)[1];data=kw['payload']
                    a={'name':n,'state':'uploaded','size':len(data),'digest':'sha256:'+('0'*64 if corrupt else c.hash256(data))};uploaded.append(a);return a
                if '/assets?' in path:
                    return uploaded
                if '/git/ref/tags/' in path:
                    return {'object':{'sha':self.control}}
                if method=='PATCH':
                    self.assertEqual(len(uploaded),4);return {'id':4,'tag_name':tg,'draft':False}
                raise AssertionError('unexpected API operation')
            with contextlib.redirect_stdout(io.StringIO()),patch.dict(os.environ,env),patch.object(gh,'scope',return_value='main'),patch.object(gh,'valid_run',return_value='21'),patch.object(gh,'api',side_effect=api):
                if corrupt:
                    with self.assertRaisesRegex(ValueError,'remote asset'):
                        gh.publish(self.folder,manifest,tg,self.control)
                else:
                    gh.publish(self.folder,manifest,tg,self.control)
            self.assertEqual(any(m=='PATCH' for m,_ in calls),not corrupt)


if __name__ == '__main__':
    unittest.main()
