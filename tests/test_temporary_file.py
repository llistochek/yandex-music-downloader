import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_credit_paths import make_track
from ymd import cli, core


class TestTemporaryFile(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.target = Path(self.directory.name, 'Song.mp3')

    def assert_no_temporary_files(self):
        self.assertEqual(list(self.target.parent.glob('.yandex-music-downloader.*.tmp')), [])

    def test_first_save_and_hook(self):
        def hook(path):
            self.assertFalse(self.target.exists())
            self.assertEqual(path.read_bytes(), b'audio')
            path.write_bytes(b'audio with tags')

        self.assertEqual(core.write_via_temporary_file(b'audio', self.target, hook), self.target)
        self.assertEqual(self.target.read_bytes(), b'audio with tags')
        self.assert_no_temporary_files()

    def test_overwrite_with_windows_rename_semantics(self):
        self.target.write_bytes(b'old audio')
        original_rename = Path.rename

        def windows_rename(path, target):
            if Path(target).exists():
                raise FileExistsError(183, 'Target already exists')
            return original_rename(path, target)

        def hook(path):
            self.assertEqual(self.target.read_bytes(), b'old audio')
            path.write_bytes(b'new audio with tags')

        with patch.object(Path, 'rename', windows_rename):
            result = core.write_via_temporary_file(b'new audio', self.target, hook)
        self.assertEqual(result, self.target)
        self.assertEqual(self.target.read_bytes(), b'new audio with tags')
        self.assert_no_temporary_files()

    def test_failed_hook_keeps_old_file(self):
        self.target.write_bytes(b'old audio')

        def hook(path):
            path.write_bytes(b'partial tags')
            raise RuntimeError('Tagging failed')

        with self.assertRaisesRegex(RuntimeError, 'Tagging failed'):
            core.write_via_temporary_file(b'new audio', self.target, hook)
        self.assertEqual(self.target.read_bytes(), b'old audio')
        self.assert_no_temporary_files()

    def test_interrupted_hook_keeps_old_file(self):
        self.target.write_bytes(b'old audio')
        for error in (InterruptedError('Interrupted'), KeyboardInterrupt()):
            with self.subTest(error=type(error)), patch.object(
                Path, 'replace', side_effect=AssertionError('Must not replace')
            ):
                def hook(path):
                    raise error

                with self.assertRaises(type(error)):
                    core.write_via_temporary_file(b'new audio', self.target, hook)
                self.assertEqual(self.target.read_bytes(), b'old audio')
                self.assert_no_temporary_files()

    def test_failed_replacement_preserves_old_file(self):
        self.target.write_bytes(b'old audio')
        for error in (PermissionError(13, 'Access denied'), OSError(32, 'File in use')):
            with self.subTest(error=error), patch.object(Path, 'replace', side_effect=error):
                with self.assertRaises(OSError) as caught:
                    core.write_via_temporary_file(b'new audio', self.target)
                self.assertIn(str(self.target), str(caught.exception))
                self.assertIn(str(error), str(caught.exception))
                self.assertEqual(self.target.read_bytes(), b'old audio')
                self.assert_no_temporary_files()

    def test_failed_write_cleans_partial_temp(self):
        self.target.write_bytes(b'old audio')
        original_write = Path.write_bytes

        def partial_write(path, data):
            original_write(path, b'partial')
            raise OSError(28, 'Disk full')

        with patch.object(Path, 'write_bytes', partial_write):
            with self.assertRaises(OSError):
                core.write_via_temporary_file(b'new audio', self.target)
        self.assertEqual(self.target.read_bytes(), b'old audio')
        self.assert_no_temporary_files()

    def test_cleanup_error_does_not_hide_primary_error(self):
        self.target.write_bytes(b'old audio')
        with (
            patch.object(Path, 'replace', side_effect=PermissionError('Replacement blocked')),
            patch.object(Path, 'unlink', side_effect=PermissionError('Cleanup blocked')),
            self.assertLogs('yandex-music-downloader', level='ERROR') as logs,
        ):
            with self.assertRaisesRegex(OSError, 'Replacement blocked'):
                core.write_via_temporary_file(b'new audio', self.target)
        self.assertIn('Cleanup blocked', '\n'.join(logs.output))
        self.assertEqual(self.target.read_bytes(), b'old audio')

    def test_failed_download_keeps_old_file(self):
        self.target.write_bytes(b'old audio')
        info = SimpleNamespace(file_format=SimpleNamespace(container=core.Container.MP3))
        track = core.DownloadableTrack(info, self.target, make_track())
        with (
            patch.object(core.api, 'download_track', side_effect=RuntimeError('Download failed')),
            patch.object(core, 'write_via_temporary_file') as writer,
        ):
            with self.assertRaisesRegex(RuntimeError, 'Download failed'):
                core.download_track(track)
            writer.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b'old audio')
        self.assert_no_temporary_files()

    def test_cli_existing_file_and_save_failure(self):
        self.target.write_bytes(b'old audio')
        track = make_track()
        track.client.tracks.return_value = [track]
        info = SimpleNamespace(bitrate=128, file_format=SimpleNamespace(
            codec=SimpleNamespace(name='MP3')))
        argv = ['ymd', '--token', 'test', '--track-id', '123', '--dir',
                self.directory.name, '--path-pattern', '#title']

        def convert(t, q, p):
            return core.DownloadableTrack(info, Path(str(p) + '.mp3'), t)

        def download(**kwargs):
            return core.write_via_temporary_file(b'new audio', kwargs['track_info'].path)

        with (
            patch.object(core, 'init_client', return_value=track.client),
            patch.object(core, 'to_downloadable_track', side_effect=convert),
            patch.object(core, 'download_track', side_effect=download) as downloader,
        ):
            with patch.object(sys, 'argv', argv + ['--skip-existing']):
                cli.main()
                downloader.assert_not_called()
                self.assertEqual(self.target.read_bytes(), b'old audio')
            with patch.object(sys, 'argv', argv):
                cli.main()
                self.assertEqual(self.target.read_bytes(), b'new audio')
                with (
                    patch.object(Path, 'replace', side_effect=PermissionError('File locked')),
                    self.assertLogs('yandex-music-downloader', level='ERROR') as logs,
                ):
                    self.assertEqual(cli.main(), 1)
                self.assertIn('File locked', '\n'.join(logs.output))
                self.assertIn(str(self.target), '\n'.join(logs.output))
                self.assertEqual(self.target.read_bytes(), b'new audio')
                self.assert_no_temporary_files()
