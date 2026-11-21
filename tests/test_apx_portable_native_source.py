"""GUI media contracts with synthetic archives/streams; no ISO or disk opened."""
from contextlib import ExitStack
import importlib.util
import io
import json
from pathlib import Path
import socket
import stat
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch,Mock
from uuid import uuid4
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import apx_portable_native_source as source
from apx_portable_native_io import atomic
from apx_portable_native_media import c_wide
from apx_portable_native_worker import prepare


def client_module():
    path=Path(__file__).resolve().parents[1]/'scripts/portable/apx-native-source-client-v4.py'
    spec=importlib.util.spec_from_file_location('native_gui_test_client',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


class MediaContracts(unittest.TestCase):
    def test_protocol_refuses_host_paths_and_unknown_operations(self):
        good=dict(operation='upload',kind='iso',name='Windows.iso',size=2*1024**3,sha256='a'*64)
        self.assertEqual(source.request(good),'upload')
        for value in [dict(good,path='/etc/shadow'),dict(good,kind='firmware'),dict(good,size=True),
                      dict(good,sha256=''),dict(good,size=21*1024**3),{'operation':'install'}]:
            with self.subTest(value=value),self.assertRaises(ValueError):source.request(value)
        with self.assertRaises(ValueError):source.request(dict(operation='configure',iso_token=str(uuid4()),driver_token='',image_index=True))

    def test_workload_peer_is_refused_before_headers_or_file_operations(self):
        server,client=socket.socketpair()
        peer=SimpleNamespace(HostServicesPeer=lambda *args:args,
            authorize_active_environment_peer=lambda credentials:SimpleNamespace(name='gaming',role='graphical-base'))
        with patch.object(source,'upload') as upload,patch.object(source,'activity') as activity:
            source.handle(server,peer)
            result=source.receive(client)
            self.assertFalse(result['ok']);upload.assert_not_called();activity.assert_not_called()
        client.close()

    def test_short_stream_and_large_header_fail_closed(self):
        left,right=socket.socketpair()
        left.sendall(b'\0\0\x40\0');left.close()
        with self.assertRaises(ValueError):source.receive(right)
        right.close()
        left,right=socket.socketpair();left.sendall(b'ab');left.close()
        with self.assertRaises(ValueError):source.exact(right,3)
        right.close()

    def test_zip_drivers_become_regular_relative_tar_without_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);archive=root/'driver.zip';target=root/'drivers.tar'
            with zipfile.ZipFile(archive,'w') as package:
                package.writestr('Vendor/driver.INF','[Version]\nSignature="$Windows NT$"\n')
                package.writestr('Vendor/driver.sys',b'driver')
                package.writestr('Vendor/driver.cat',b'catalogue')
            source.normalize_drivers(archive,target)
            with tarfile.open(target) as package:
                self.assertEqual({p.name for p in package},{'Vendor/driver.INF','Vendor/driver.sys','Vendor/driver.cat'})
                for item in package:self.assertTrue(item.isfile());self.assertEqual(item.mode,0o644)

    def test_archive_traversal_links_case_collisions_exe_only_and_size_refused(self):
        for kind in ['traversal','link','collision','prefix','depth','exe-only','oversize']:
            with self.subTest(kind=kind),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);archive=root/'drivers.zip'
                with zipfile.ZipFile(archive,'w') as package:
                    if kind=='traversal':package.writestr('../driver.inf','bad')
                    elif kind=='link':
                        item=zipfile.ZipInfo('driver.inf');item.create_system=3;item.external_attr=(stat.S_IFLNK|0o777)<<16
                        package.writestr(item,'/etc/shadow')
                    elif kind=='collision':package.writestr('Driver.inf','one');package.writestr('driver.INF','two')
                    elif kind=='prefix':package.writestr('driver.inf','one');package.writestr('driver.inf/child.sys','two')
                    elif kind=='depth':package.writestr('/'.join(['deep']*14+['driver.inf']),'driver')
                    elif kind=='exe-only':package.writestr('setup.exe','not executed')
                    else:package.writestr('driver.inf','123456')
                with patch.object(source,'MAX_DRIVERS',4 if kind=='oversize' else 4*1024**3):
                    with self.assertRaises(ValueError):source.normalize_drivers(archive,root/'output.tar')
                self.assertFalse((root.parent/'driver.inf').exists())

    def test_driver_folder_packs_only_selected_regular_files(self):
        client=client_module()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);folder=root/'drivers';folder.mkdir();(folder/'real.inf').write_text('driver')
            client.pack_folder(folder,root/'drivers.tar')
            with tarfile.open(root/'drivers.tar') as package:self.assertEqual(package.getnames(),['real.inf'])
            (folder/'link.sys').symlink_to('/etc/shadow')
            with self.assertRaises(OSError):client.pack_folder(folder,root/'rejected.tar')
        for path in ['https://example.org/driver.zip','file://other-computer/etc/shadow','relative.iso']:
            with self.assertRaises(ValueError):client.local_path(path)

    def test_checksum_mismatch_discards_upload_before_inspection(self):
        with tempfile.TemporaryDirectory() as directory,ExitStack() as stack:
            root=Path(directory)
            for name,path in [('STATE',root),('IMPORTS',root/'imports'),('INDEX',root/'index.json'),('ACTIVITY',root/'activity.json')]:stack.enter_context(patch.object(source,name,path))
            stack.enter_context(patch.object(source.shutil,'disk_usage',return_value=SimpleNamespace(free=256*1024**3)))
            inspection=stack.enter_context(patch.object(source,'editions'))
            conn=Mock();conn.recv.return_value=b'bad'
            with self.assertRaisesRegex(ValueError,'SHA-256'):source.upload(conn,dict(kind='iso',size=3,name='Windows.iso',sha256='a'*64),lambda:None)
            inspection.assert_not_called();self.assertEqual(list((root/'imports').iterdir()),[])
            self.assertFalse((root/'source.json').exists())

    def test_hub_revocation_during_inspection_discards_import(self):
        with tempfile.TemporaryDirectory() as directory,ExitStack() as stack:
            root=Path(directory)
            for name,path in [('STATE',root),('IMPORTS',root/'imports'),('INDEX',root/'index.json'),('ACTIVITY',root/'activity.json')]:stack.enter_context(patch.object(source,name,path))
            stack.enter_context(patch.object(source.shutil,'disk_usage',return_value=SimpleNamespace(free=256*1024**3)))
            stack.enter_context(patch.object(source,'editions',return_value=[dict(index=6,name='Windows Pro')]))
            conn=Mock();conn.recv.return_value=b'abc'
            authorize=Mock(side_effect=[None,PermissionError('Hub changed')])
            with self.assertRaises(PermissionError):source.upload(conn,dict(kind='iso',size=3,name='Windows.iso',sha256=''),authorize)
            self.assertEqual(list((root/'imports').iterdir()),[])
            self.assertFalse((root/'index.json').exists());self.assertFalse((root/'source.json').exists())

    def test_configure_requires_detected_edition_and_never_queues_installation(self):
        iso_token=str(uuid4());driver_token=str(uuid4())
        with tempfile.TemporaryDirectory() as directory,ExitStack() as stack:
            root=Path(directory);imports=root/'imports';imports.mkdir()
            for name,path in [('STATE',root),('IMPORTS',imports),('INDEX',root/'index.json'),('ACTIVITY',root/'activity.json')]:stack.enter_context(patch.object(source,name,path))
            stack.enter_context(patch.object(source,'regular',side_effect=lambda path,**kw:path))
            records={iso_token:dict(schema=4,profile='apx-native-source-import-v4',token=iso_token,kind='iso',name='Windows.iso',size=2*1024**3,sha256='a'*64,editions=[dict(index=6,name='Windows Pro')]),
                driver_token:dict(schema=4,profile='apx-native-source-import-v4',token=driver_token,kind='drivers',name='Drivers.zip',size=100,sha256='b'*64)}
            for token,record in records.items():
                folder=imports/token;folder.mkdir();atomic(folder/'metadata.json',record)
            value=dict(operation='configure',iso_token=iso_token,driver_token=driver_token,image_index=1)
            with self.assertRaisesRegex(ValueError,'edição'):source.configure(value,lambda:None)
            value['image_index']=6
            result=source.configure(value,lambda:None)
            self.assertTrue(result['source_ready']);self.assertEqual(result['image_index'],6)
            record=json.loads((root/'source.json').read_text())
            self.assertEqual(record['iso'],str(imports/iso_token/'source.iso'))
            self.assertFalse((root/'pending.json').exists())
            # An imported replacement driver is not implicitly accepted.
            newer=str(uuid4());folder=imports/newer;folder.mkdir()
            atomic(folder/'metadata.json',dict(records[driver_token],token=newer))
            atomic(root/'index.json',dict(iso=iso_token,drivers=newer))
            self.assertFalse(source.status()['source_ready'])

    def test_changed_gui_source_invalidates_preview_before_hardware_access(self):
        # The strict planner is mocked only to isolate source binding here.
        with patch('apx_portable_native_worker.validate_plan',return_value={}),patch('apx_portable_native_worker.trusted',return_value={'image_index':2}),patch('apx_portable_native_worker.disk_for') as disk:
            with self.assertRaisesRegex(ValueError,'mudaram'):prepare(dict(plan={},source_sha256='a'*64))
            disk.assert_not_called()

    def test_unicode_driver_names_escape_into_valid_c_wide_strings(self):
        self.assertEqual(c_wide(''), 'L""')
        self.assertEqual(c_wide('Réseau/driver.sys'), 'L"R\\u00e9seau/driver.sys"')
        self.assertEqual(c_wide('a"b'), 'L"a\\"b"')
        with self.assertRaises(ValueError):c_wide('bad\npath')


if __name__=='__main__':unittest.main()
