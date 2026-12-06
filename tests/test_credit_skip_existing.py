import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_credit_paths import make_track
from ymd import cli, core


class TestCreditSkipExisting(unittest.TestCase):
    def run_route(self, pattern, add_credits, skip_existing, existing, credits):
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            if existing:
                path = Path(tmp, existing)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            track = make_track()
            client = track.client
            client.tracks.return_value = [track]
            argv = ['ymd', '--token', 'test', '--track-id', '123',
                    '--dir', tmp, '--path-pattern', pattern]
            if add_credits:
                argv.append('--add-credits')
            if skip_existing:
                argv.append('--skip-existing')
            info = SimpleNamespace(bitrate=128, file_format=SimpleNamespace(
                codec=SimpleNamespace(name='MP3')))
            original_prepare = core.prepare_base_path

            def fetch(*args):
                events.append('credits')
                return credits

            def prepare(*args, **kwargs):
                events.append('path')
                return original_prepare(*args, **kwargs)

            def convert(t, q, p):
                events.append('convert')
                return core.DownloadableTrack(info, p, t)

            def download(**kwargs):
                events.append('download')
                self.assertEqual(kwargs['track_info'].credits,
                                 credits if 'credits' in events else None)
                self.assertEqual(kwargs['add_credits'], add_credits)

            with (
                patch.object(sys, 'argv', argv),
                patch.object(core, 'init_client', return_value=client),
                patch.object(core, 'fetch_track_credits', side_effect=fetch),
                patch.object(core, 'prepare_base_path', side_effect=prepare),
                patch.object(core, 'to_downloadable_track', side_effect=convert),
                patch.object(core, 'download_track', side_effect=download),
            ):
                cli.main()
        return events

    def test_existing_without_author_path(self):
        for suffix in core.AUDIO_FILE_SUFFIXES:
            with self.subTest(suffix=suffix):
                self.assertEqual(self.run_route('#title', True, True,
                    'Song' + suffix, {'composer': 'A'}), ['path'])

    def test_new_file_with_tags_only(self):
        for skip in (False, True):
            for credits in ({}, {'composer': 'A'}):
                with self.subTest(skip=skip, credits=credits):
                    self.assertEqual(self.run_route('#title', True, skip,
                        None, credits), ['path', 'credits', 'convert', 'download'])

    def test_existing_file_without_skip_is_not_skipped(self):
        self.assertEqual(self.run_route('#title', True, False,
            'Song.mp3', {}), ['path', 'credits', 'convert', 'download'])

    def test_author_path_existing_file(self):
        for flag in (False, True):
            for credits, filename in (({'composer': 'A'}, 'A/Song.mp3'),
                                      ({}, 'Автор не заполнен/Song.mp3')):
                with self.subTest(flag=flag, credits=credits):
                    self.assertEqual(self.run_route('#writer-semicolon/#title',
                        flag, True, filename, credits), ['credits', 'path'])

    def test_author_path_new_file(self):
        for flag in (False, True):
            for credits in ({}, {'composer': 'A'}):
                with self.subTest(flag=flag, credits=credits):
                    self.assertEqual(self.run_route('#composer-amp/#title',
                        flag, True, None, credits),
                        ['credits', 'path', 'convert', 'download'])

    def test_no_author_features(self):
        self.assertEqual(self.run_route('#title', False, True, None, {}),
                         ['path', 'convert', 'download'])
        self.assertEqual(self.run_route('#title', False, True, 'Song.mp3', {}),
                         ['path'])
