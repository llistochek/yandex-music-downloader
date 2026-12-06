import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ymd import cli, core


class Track(dict):
    __getattr__ = dict.__getitem__


def make_track():
    return Track(id=123, title='Song', version=None, available=True,
                 artists=[SimpleNamespace(name='Artist', id=12)], albums=[],
                 client=Mock(), cover_uri=None)


class TestCreditPaths(unittest.TestCase):
    def test_old_path(self):
        self.assertEqual(core.prepare_base_path(Path('#track-artist - #title - #year'), make_track()), Path('Artist - Song - None'))

    def test_aliases_and_missing(self):
        pattern = Path('#title - [#writer] - [#composer] - [#lyricist]')
        self.assertEqual(core.prepare_base_path(pattern, make_track(), credits={'composer': 'A, B', 'lyricist': 'C'}), Path('Song - [A_ B] - [A_ B] - [C]'))
        self.assertEqual(core.prepare_base_path(pattern, make_track()), Path('Song - [] - [] - []'))

    def test_unsafe_path(self):
        self.assertEqual(core.prepare_base_path(Path('#writer - #title'), make_track(), True, credits={'composer': 'A/B, C'}), Path('A_B, C - Song'))

    def test_length(self):
        result = core.prepare_base_path(Path('#writer'), make_track(), credits={'composer': 'Я' * 400})
        encoding = 'utf-16-le' if sys.platform == 'win32' else sys.getfilesystemencoding()
        limit = core.MAX_FILE_NAME_BYTE_LENGTH_WITHOUT_SUFFIX * (2 if sys.platform == 'win32' else 1)
        self.assertLessEqual(len(str(result).encode(encoding)), limit)

    def test_cli_routes(self):
        for pattern, flag, skip, response in [
            ('#title', False, False, {}), ('#title', True, False, {'composer':'A'}),
            ('#title-#writer', False, False, {'composer':'A'}),
            ('#title-#writer', True, False, {}), ('#title-#writer', True, True, {'composer':'A'}),
            ('#title', True, True, {'composer':'A'}),
        ]:
            with self.subTest(pattern=pattern, flag=flag, skip=skip), tempfile.TemporaryDirectory() as tmp:
                track = make_track()
                client = track.client
                client.tracks.return_value = [track]
                argv = ['ymd', '--token', 'test', '--track-id', '123', '--dir', tmp, '--path-pattern', pattern]
                if flag: argv.append('--add-credits')
                if skip:
                    argv.append('--skip-existing')
                    Path(tmp, 'Song-A.mp3' if '#writer' in pattern else 'Song.mp3').touch()
                info = SimpleNamespace(bitrate=128, file_format=SimpleNamespace(codec=SimpleNamespace(name='MP3')))
                with patch.object(sys, 'argv', argv), patch.object(core, 'init_client', return_value=client), patch.object(core, 'fetch_track_credits', return_value=response) as fetch, patch.object(core, 'to_downloadable_track', side_effect=lambda t,q,p: core.DownloadableTrack(info,p,t)) as convert, patch.object(core, 'download_track') as download:
                    cli.main()
                    self.assertEqual(fetch.call_count, int('#writer' in pattern or (flag and not skip)))
                    if skip:
                        download.assert_not_called()
                        convert.assert_not_called()
                    else:
                        download.assert_called_once()
                        self.assertEqual(download.call_args.kwargs['track_info'].credits, response if flag or '#writer' in pattern else None)
                        self.assertEqual(download.call_args.kwargs['add_credits'], flag)

    def test_download_reuses_credits(self):
        for stored, flag, expected_calls, expected in [
            (None, True, 1, {'composer':'B'}), ({}, True, 0, {}),
            ({'composer':'A'}, True, 0, {'composer':'A'}),
            ({'composer':'A'}, False, 0, None), (None, False, 0, None),
        ]:
            with self.subTest(stored=stored, flag=flag):
                track = make_track()
                info = SimpleNamespace(file_format=SimpleNamespace(container=core.Container.MP3))
                item = core.DownloadableTrack(info, Path('Song.mp3'), track)
                item.credits = stored
                with patch.object(core, 'fetch_track_credits', return_value={'composer':'B'}) as fetch, patch.object(core.api, 'download_track', return_value=b'audio'), patch.object(core, 'write_via_temporary_file', side_effect=lambda data,path,temporary_file_hook: temporary_file_hook(path)), patch.object(core, 'set_tags') as tags:
                    core.download_track(item, add_credits=flag)
                    self.assertEqual(fetch.call_count, expected_calls)
                    self.assertEqual(tags.call_args.kwargs['credits'], expected)
