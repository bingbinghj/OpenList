import argparse
import hashlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock

spec=importlib.util.spec_from_file_location('lite_manager',Path(__file__).with_name('manager.py'))
manager=importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)

class InstallerTest(unittest.TestCase):
    def test_port_and_directory_inputs(self):
        for value in ('/','/etc','/var/lib','relative/path','/opt/has space'):
            with self.subTest(value=value),self.assertRaises(ValueError):
                manager.safe_path(value)
        for value in ('0','65536','-1','not-a-port'):
            with self.subTest(value=value),self.assertRaises(ValueError):
                manager.port(value)
        self.assertEqual(manager.port('5244'),5244)

    def test_update_reuses_saved_paths_and_rejects_foreign_state(self):
        with tempfile.TemporaryDirectory() as directory:
            prefix=Path(directory)/'program'
            data=Path(directory)/'accounts'
            prefix.mkdir()
            state={'owner':'openlist-lite','service':'openlist-lite','data':str(data),'port':15244}
            manager.save(prefix/'.install.json',state)
            args=manager.parser().parse_args(['lite','update','--prefix',str(prefix)])
            self.assertEqual(manager.lite_paths(args),(prefix,data,15244))
            for replacement in ({},[],dict(state,owner='other'),dict(state,service='other')):
                manager.save(prefix/'.install.json',replacement)
                with self.subTest(state=replacement),self.assertRaises(RuntimeError):
                    manager.lite_paths(args)

    def test_program_and_account_directories_must_be_separate(self):
        for data in ('/opt/openlist-lite','/opt/openlist-lite/accounts','/opt'):
            args=manager.parser().parse_args(['lite','install','--data',data])
            with self.subTest(data=data),self.assertRaises(ValueError):
                manager.lite_paths(args)

    def make_archive(self,directory,elf_machine=62,symlink=False,entries=1,little_endian=True):
        binary=bytearray(64)
        binary[:6]=b'\x7fELF\x02\x01'
        if not little_endian:
            binary[5]=2
        binary[18:20]=elf_machine.to_bytes(2,'little')
        archive=Path(directory)/'openlist-lite-linux-amd64.tar.gz'
        with tarfile.open(archive,'w:gz') as tar:
            info=tarfile.TarInfo('openlist-lite')
            info.size=len(binary)
            if symlink:
                info.type=tarfile.SYMTYPE
                info.linkname='/etc/passwd'
                info.size=0
            for _ in range(entries):
                tar.addfile(info,None if symlink else io.BytesIO(binary))
        sums=Path(directory)/'sha256sums.txt'
        sums.write_text(hashlib.sha256(archive.read_bytes()).hexdigest()+'  '+archive.name+'\n')
        return manager.parser().parse_args(['lite','install','--artifact',str(archive),'--sha256-file',str(sums)])

    def test_release_checksum_architecture_and_nonfile_entries(self):
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(manager.platform,'machine',return_value='x86_64'),mock.patch.object(manager,'run',return_value=subprocess.CompletedProcess([],0,'','')):
            args=self.make_archive(directory)
            self.assertEqual(manager.archive_for(args,directory).read_bytes()[:6],b'\x7fELF\x02\x01')
            Path(args.sha256_file).write_text('0'*64+'  '+Path(args.artifact).name+'\n')
            with self.assertRaises(RuntimeError):
                manager.archive_for(args,directory)
            with self.assertRaises(RuntimeError):
                manager.archive_for(self.make_archive(directory,183),directory)
            with self.assertRaises(RuntimeError):
                manager.archive_for(self.make_archive(directory,symlink=True),directory)
            for options in ({'entries':0},{'entries':2},{'little_endian':False}):
                with self.subTest(options=options),self.assertRaises(RuntimeError):
                    manager.archive_for(self.make_archive(directory,**options),directory)

    def test_uninstall_does_not_stop_a_replaced_service(self):
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(manager,'run') as run:
            prefix=Path(directory)/'program'
            data=Path(directory)/'accounts'
            units=Path(directory)/'units'
            units.mkdir()
            manager.save(prefix/'.install.json',{'owner':'openlist-lite','service':'openlist-lite','data':str(data),'port':5244})
            unit=units/'openlist-lite.service'
            unit.write_text('[Service]\nExecStart=/other/software\n')
            args=manager.parser().parse_args(['lite','uninstall','--prefix',str(prefix),'--yes'])
            with mock.patch.object(manager,'SYSTEMD',units),self.assertRaises(RuntimeError):
                manager.remove_lite(args)
            run.assert_not_called()
            self.assertTrue(unit.exists())
            self.assertTrue(prefix.exists())

if __name__=='__main__':
    unittest.main()
