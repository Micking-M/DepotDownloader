# Added by Maintenance Contributors on 2026-12-30. See LICENSE.
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import candidate as c
import local_managed as local


class LocalManaged(unittest.TestCase):
    def test_actual_package_bytes_and_source_metadata_are_bound(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            cache=root/'packages'; folder=cache/'example/1.0.0'
            folder.mkdir(parents=True)
            data=b'public package fixture'
            (folder/'example.1.0.0.nupkg').write_bytes(data)
            sha512=base64.b64encode(hashlib.sha512(data).digest()).decode()
            (folder/'example.1.0.0.nupkg.sha512').write_text(sha512)
            content=base64.b64encode(hashlib.sha512(b'signature-independent fixture').digest()).decode()
            (folder/'.nupkg.metadata').write_text(json.dumps({'contentHash':content}))
            (folder/'example.nuspec').write_text('<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd"><metadata><id>Example</id><version>1.0.0</version><license type="expression">MIT</license><repository type="git" url="https://example.invalid/source" commit="abc" /></metadata></package>')
            graph=root/'project.assets.json'
            graph.write_text(json.dumps({'libraries':{'Example/1.0.0':{'path':'example/1.0.0','sha512':content,'type':'package'}},
                                        'targets':{'net10.0/win-x64':{'Example/1.0.0':{'runtime':{'lib/Example.dll':{}}}}}}))
            inv=local.package_inventory(graph,cache)
            record=inv['packages']['Example/1.0.0']
            self.assertEqual(record['sha256'], c.hash256(data))
            self.assertEqual(record['source']['commit'],'abc')
            self.assertTrue(record['runtimeAssets'])
            self.assertEqual(record['nugetContentHash'],content)
            (folder/'example.1.0.0.nupkg').write_bytes(data+b'changed')
            with self.assertRaisesRegex(ValueError,'hash mismatch'):
                local.package_inventory(graph,cache)

    def test_no_write_into_existing_output(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td); token=path/'sentinel'; token.write_bytes(b'keep')
            with patch.object(local,'command') as command:
                with self.assertRaisesRegex(ValueError,'new, private'):
                    local.build(path,'not-an-sdk')
                command.assert_not_called()
            self.assertEqual(token.read_bytes(),b'keep')

    def test_output_cannot_recursively_copy_itself(self):
        with tempfile.TemporaryDirectory() as td, patch.object(local,'ROOT',Path(td)):
            path=Path(td)/'maintenance/local-output'
            with self.assertRaisesRegex(ValueError,'copied source subtree'):
                local.build(path,'not-an-sdk')
            self.assertFalse(path.exists())

    def test_source_copy_excludes_generated_state(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/'root';dest=Path(td)/'dest'
            for folder in ('DepotDownloader','tests','Icon','maintenance'):
                d=root/folder;d.mkdir(parents=True)
                (d/'source.txt').write_bytes(b'source')
                (d/'obj').mkdir();(d/'obj/ignore.txt').write_bytes(b'generated')
            for fname in ('global.json','LICENSE','README.md','.editorconfig','.gitattributes','DepotDownloader.sln'):
                (root/fname).write_bytes(b'fixture')
            copied=local.copy_source(root,dest)
            self.assertEqual(set(copied),{'global.json','LICENSE','README.md','.editorconfig','.gitattributes','DepotDownloader.sln',*[n+'/source.txt' for n in ('DepotDownloader','tests','Icon','maintenance')]})
            self.assertFalse((dest/'DepotDownloader/obj').exists())

    def test_owner_acknowledgement_not_a_distribution_right(self):
        p={'schemaVersion':1,'decision':'owner-approved','upstreamCommit':None,'patchSeriesSha256':None,'noticesSha256':None,'materials':{}}
        with patch.object(c,'at',return_value=c.canonical(p)):
            with self.assertRaisesRegex(ValueError,'unknown distribution decision'):
                c.distribution(None,None,'a'*40,'b'*64,b'notice')
        p['decision']='pending'
        with patch.object(c,'at',return_value=c.canonical(p)):
            self.assertFalse(c.distribution(None,None,'a'*40,'b'*64,b'notice'))


if __name__=='__main__':
    unittest.main()
