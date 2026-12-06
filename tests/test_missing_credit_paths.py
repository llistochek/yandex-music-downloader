import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import patch

from test_credit_paths import make_track
from ymd import cli, core


FALLBACK = 'Автор не заполнен'
CREDIT_PLACEHOLDERS = tuple(
    field + suffix
    for field in ('#writer', '#composer', '#lyricist')
    for suffix in ('', '-amp', '-semicolon')
)


class TestMissingCreditPaths(unittest.TestCase):
    def test_all_empty_credit_placeholders(self):
        for placeholder in CREDIT_PLACEHOLDERS:
            for unsafe in (False, True):
                for normalize in (False, True):
                    with self.subTest(placeholder=placeholder, unsafe=unsafe,
                                      normalize=normalize):
                        result = core.prepare_base_path(
                            Path(placeholder), make_track(), unsafe,
                            credits={}, normalize_titles=normalize,
                        )
                        self.assertEqual(result, Path(FALLBACK))

    def test_missing_folder_and_filename_components(self):
        for pattern, expected in (
            ('#writer/#title', Path(FALLBACK, 'Song')),
            ('#title/#lyricist', Path('Song', FALLBACK)),
            ('#writer/#lyricist-semicolon/#title', Path(FALLBACK, FALLBACK, 'Song')),
            ('Collection/#writer/#title', Path('Collection', FALLBACK, 'Song')),
            ('#writer/#lyricist', Path(FALLBACK, FALLBACK)),
        ):
            with self.subTest(pattern=pattern):
                result = core.prepare_base_path(Path(pattern), make_track())
                self.assertEqual(result, expected)
                self.assertFalse(result.is_absolute())

    def test_other_metadata_and_literal_text_are_preserved(self):
        for pattern, expected in (
            ('#track-artist - #title - [#writer] - [#lyricist]', 'Artist - Song - [] - []'),
            ('#title [#writer]', 'Song []'),
            ('Collection #writer/#title', 'Collection /Song'),
            ('[#writer]/#title', '[]/Song'),
            ('#writer#lyricist', 'A'),
        ):
            with self.subTest(pattern=pattern):
                credits = {'composer': 'A'} if pattern == '#writer#lyricist' else {}
                result = core.prepare_base_path(Path(pattern), make_track(), credits=credits)
                self.assertEqual(result, Path(expected))

    def test_available_author_is_not_replaced_or_mutated(self):
        credits = {'composer': 'A, B', 'lyricist': ''}
        result = core.prepare_base_path(
            Path('#writer-semicolon/#lyricist/#composer-amp'), make_track(),
            credits=credits,
        )
        self.assertEqual(result, Path('A;B', FALLBACK, 'A & B'))
        self.assertEqual(credits, {'composer': 'A, B', 'lyricist': ''})

    def test_empty_or_dot_components_from_missing_credits(self):
        for pattern in (' #writer ', '.#writer', '#writer..', '#writer#lyricist'):
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    core.prepare_base_path(Path(pattern), make_track()), Path(FALLBACK)
                )
        # Intentional absolute paths are not converted to relative paths.
        root = Path.cwd().anchor
        self.assertEqual(
            core.prepare_base_path(Path(root, '#writer', '#title'), make_track()),
            Path(root, FALLBACK, 'Song'),
        )

    def test_cli_uses_same_fallback_for_download_and_skip(self):
        for skip in (False, True):
            with self.subTest(skip=skip), tempfile.TemporaryDirectory() as tmp:
                track = make_track()
                client = track.client
                client.tracks.return_value = [track]
                credits = {}
                base_path = Path(tmp, FALLBACK, 'Song')
                argv = ['ymd', '--token', 'test', '--track-id', '123',
                        '--dir', tmp, '--path-pattern', '#writer/#title', '--add-credits']
                if skip:
                    argv.append('--skip-existing')
                    base_path.parent.mkdir()
                    Path(str(base_path) + '.mp3').touch()
                info = SimpleNamespace(
                    bitrate=128, file_format=SimpleNamespace(codec=SimpleNamespace(name='MP3'))
                )
                with (
                    patch.object(sys, 'argv', argv),
                    patch.object(core, 'init_client', return_value=client),
                    patch.object(core, 'fetch_track_credits', return_value=credits) as fetch,
                    patch.object(core, 'to_downloadable_track', side_effect=lambda t, q, p: core.DownloadableTrack(info, p, t)) as convert,
                    patch.object(core, 'download_track') as download,
                    patch.object(Path, 'mkdir', autospec=True),
                ):
                    cli.main()
                fetch.assert_called_once_with(client, track.id)
                if skip:
                    convert.assert_not_called()
                    download.assert_not_called()
                else:
                    self.assertEqual(convert.call_args.args[2], base_path)
                    self.assertEqual(download.call_args.kwargs['track_info'].credits, {})
                    self.assertEqual(credits, {})

    def test_fallback_is_not_written_to_audio_tags(self):
        from test_normalize_titles import sample

        for container, tag_class, composer_key, lyricist_key in (
            (core.Container.MP3, core.MP3, 'TCOM', 'TEXT'),
            (core.Container.MP4, core.MP4, '\xa9wrt', '----:com.apple.iTunes:LYRICIST'),
            (core.Container.FLAC, core.FLAC, 'composer', 'lyricist'),
        ):
            for credits in ({}, {'lyricist': 'Real Author'}):
                with self.subTest(container=container, credits=credits):
                    class Tag(tag_class):
                        def __init__(self):
                            self.values = {}

                        def __setitem__(self, key, value):
                            self.values[key] = value

                        def save(self):
                            pass

                    track = sample()
                    path = core.prepare_base_path(Path('#writer'), track, credits=credits)
                    self.assertEqual(path, Path(FALLBACK))
                    info = SimpleNamespace(file_format=SimpleNamespace(container=container))
                    item = core.DownloadableTrack(info, path, track, credits=credits)
                    tag = Tag()
                    with (
                        patch.dict(core.CONTAINER_MUTAGEN_MAPPING, {container: lambda path: tag}),
                        patch.object(core.api, 'download_track', return_value=b'audio'),
                        patch.object(core, 'write_via_temporary_file', side_effect=lambda data, path, temporary_file_hook: temporary_file_hook(path)),
                        patch.object(core, 'fetch_track_credits') as fetch,
                    ):
                        core.download_track(item, add_credits=True)
                    fetch.assert_not_called()
                    self.assertNotIn(composer_key, tag.values)
                    if credits:
                        value = tag.values[lyricist_key]
                        if container == core.Container.MP3:
                            self.assertEqual(value.text, ['Real Author'])
                        elif container == core.Container.MP4:
                            self.assertEqual(value, [b'Real Author'])
                        else:
                            self.assertEqual(value, 'Real Author')
                    else:
                        self.assertNotIn(lyricist_key, tag.values)
                    self.assertNotIn(FALLBACK, repr(tag.values))

    def test_windows_path_anchors(self):
        # PureWindowsPath models Windows path syntax on non-Windows test hosts.
        for pattern, expected in (
            (r'#writer\#title', r'Автор не заполнен\Song'),
            (r'C:\#writer\#title', r'C:\Автор не заполнен\Song'),
            (r'C:#writer\#title', r'C:Автор не заполнен\Song'),
            (r'\\server\share\#writer\#title', r'\\server\share\Автор не заполнен\Song'),
        ):
            with self.subTest(pattern=pattern):
                with (
                    patch.object(core, 'Path', PureWindowsPath),
                    patch.object(core.os, 'sep', '\\'),
                    patch.object(core.sys, 'platform', 'win32'),
                ):
                    result = core.prepare_base_path(PureWindowsPath(pattern), make_track())
                self.assertEqual(result, PureWindowsPath(expected))
