import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ymd import cli, core
from test_credit_paths import make_track, Track


def sample():
    track = make_track()
    track.update(title='КОТ шрёдингера', version='LIVE MIX', artists=[SimpleNamespace(name='NABAZE', id=12), SimpleNamespace(name='IREKA', id=34)])
    track['albums'] = [Track(id=56, title='THE BEST OF', version=None, year=2026, track_position=None, artists=[SimpleNamespace(name='VARIOUS ARTISTS', id=78)], volumes=None, genre='POP ROCK', release_date=None)]
    return track


CREDITS = {'composer': 'кривенко родион валериевич, JOHN DOE', 'lyricist': 'Задорожняя Наталия Александровна'}


class TestNormalizeTitles(unittest.TestCase):
    def test_path_opt_in(self):
        pattern = Path('FIXED - #track-artist - #title - #album - #year - [#writer] - [#lyricist]')
        track = sample()
        self.assertEqual(str(core.prepare_base_path(pattern, track, credits=CREDITS, normalize_titles=True)), 'FIXED - Nabaze_ Ireka - КОТ шрёдингера (Live Mix) - The Best Of - 2026 - [Кривенко Родион Валериевич_ John Doe] - [Задорожняя Наталия Александровна]')
        self.assertIn('NABAZE_ IREKA', str(core.prepare_base_path(pattern, track, credits=CREDITS)))
        self.assertEqual(track.title, 'КОТ шрёдингера')
        self.assertEqual(CREDITS['composer'], 'кривенко родион валериевич, JOHN DOE')

    def test_missing_and_ids(self):
        self.assertEqual(core.prepare_base_path(Path('#artist-id - #track-id - [#writer]'), sample(), normalize_titles=True), Path('12 - 123 - []'))

    def test_unsafe_and_album_artist(self):
        self.assertEqual(core.prepare_base_path(Path('#track-artist - #album-artist'), sample(), True, normalize_titles=True), Path('Nabaze, Ireka - Various Artists'))

    def test_tags_all_formats(self):
        for container, cls in [(core.Container.MP3, core.MP3), (core.Container.MP4, core.MP4), (core.Container.FLAC, core.FLAC)]:
            for enabled in (False, True):
                with self.subTest(container=container, enabled=enabled):
                    class Tag(cls):
                        def __init__(self, path): self.values = {}
                        def __setitem__(self, k, v): self.values[k] = v
                        def save(self): pass
                    tag = Tag(None)
                    with patch.dict(core.CONTAINER_MUTAGEN_MAPPING, {container: lambda path: tag}):
                        core.set_tags(Path('unused'), sample(), container, 'UNCHANGED lyrics', None, 1, credits=CREDITS, normalize_titles=enabled)
                    title = 'КОТ шрёдингера (Live Mix)' if enabled else 'КОТ шрёдингера (LIVE MIX)'
                    composer = 'Кривенко Родион Валериевич, John Doe' if enabled else CREDITS['composer']
                    artists = ['Nabaze', 'Ireka'] if enabled else ['NABAZE', 'IREKA']
                    if container == core.Container.MP3:
                        self.assertEqual(tag.values['TIT2'].text, [title]); self.assertEqual(tag.values['TCOM'].text, [composer]); self.assertEqual(tag.values['TPE1'].text, artists); self.assertEqual(tag.values['USLT'].text, 'UNCHANGED lyrics')
                    elif container == core.Container.MP4:
                        self.assertEqual(tag.values['\xa9nam'], title); self.assertEqual(tag.values['\xa9wrt'], composer); self.assertEqual(tag.values['\xa9ART'], '; '.join(artists)); self.assertEqual(tag.values['\xa9lyr'], 'UNCHANGED lyrics')
                    else:
                        self.assertEqual(tag.values['title'], title); self.assertEqual(tag.values['composer'], composer); self.assertEqual(tag.values['artist'], artists); self.assertEqual(tag.values['lyrics'], 'UNCHANGED lyrics')

    def test_cli_and_download(self):
        track = sample()
        track.client.tracks.return_value = [track]
        info = SimpleNamespace(bitrate=128, file_format=SimpleNamespace(codec=SimpleNamespace(name='MP3'), container=core.Container.MP3))
        with tempfile.TemporaryDirectory() as tmp:
            argv = ['ymd', '--token', 'test', '--track-id', '123', '--dir', tmp, '--path-pattern', '#track-artist', '--normalize-titles', '--add-credits']
            with patch.object(sys, 'argv', argv), patch.object(core, 'init_client', return_value=track.client), patch.object(core, 'fetch_track_credits', return_value=CREDITS) as fetch, patch.object(core, 'to_downloadable_track', side_effect=lambda t,q,p: core.DownloadableTrack(info,p,t)), patch.object(core.api, 'download_track', return_value=b'audio'), patch.object(core, 'write_via_temporary_file', side_effect=lambda data,path,temporary_file_hook: temporary_file_hook(path)), patch.object(core, 'set_tags') as tags:
                cli.main()
                fetch.assert_called_once()
                self.assertEqual(tags.call_args.args[0].name, 'Nabaze_ Ireka')
                self.assertTrue(tags.call_args.kwargs['normalize_titles'])
                self.assertEqual(tags.call_args.kwargs['credits'], CREDITS)
