import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from ymd import core
from test_normalize_titles import sample


def dash_track():
    track = sample()
    track.update(title='LOVE — это любовь', version='НОВАЯ – ВЕРСИЯ', artists=[SimpleNamespace(name='А - СТУДИО', id=12), SimpleNamespace(name='X — Y', id=34)])
    track.albums[0].update(title='МОЯ — ЛЮБОВЬ', version='LIVE - MIX', artists=[SimpleNamespace(name='A – B', id=78)])
    return track


class TestDashNormalization(unittest.TestCase):
    def test_title_dashes(self):
        for dash in ('-', '‐', '‑', '‒', '–', '—', '―', '−'):
            with self.subTest(dash=dash):
                self.assertEqual(core.normalize_title('LOVE ' + dash + ' это любовь'), 'LOVE-это любовь')
                self.assertEqual(core.normalize_title('a\t' + dash + '\u00a0b'), 'A-B')
        self.assertEqual(core.normalize_title('Рики-Тики-Тави'), 'Рики-Тики-Тави')

    def test_paths_all_artist_variants(self):
        track = dash_track()
        pattern = Path('#track-artist - #track-artist-amp - #track-artist-semicolon - #album-artist - #title - #album')
        for unsafe in (False, True):
            with self.subTest(unsafe=unsafe):
                artists = 'А-Студио, X-Y' if unsafe else 'А-Студио_ X-Y'
                expected = artists + ' - А-Студио & X-Y - А-Студио;X-Y - A-B - LOVE-это любовь (Новая-версия) - Моя-любовь (Live-Mix)'
                self.assertEqual(str(core.prepare_base_path(pattern, track, unsafe, normalize_titles=True)), expected)
        self.assertEqual(track.title, 'LOVE — это любовь')

    def test_opt_out_and_other_fields(self):
        track = dash_track()
        pattern = Path('#track-artist - #title - #writer')
        credits = {'composer': 'A — B'}
        self.assertEqual(str(core.prepare_base_path(pattern, track, True, credits=credits)), 'А - СТУДИО, X — Y - LOVE — это любовь (НОВАЯ – ВЕРСИЯ) - A — B')
        self.assertTrue(str(core.prepare_base_path(pattern, track, True, credits=credits, normalize_titles=True)).endswith(' - A — B'))

    def test_tags_all_formats(self):
        for container, cls, keys in [(core.Container.MP3, core.MP3, ('TIT2', 'TALB', 'TPE1', 'TPE2')), (core.Container.MP4, core.MP4, ('\xa9nam', '\xa9alb', '\xa9ART', 'aART')), (core.Container.FLAC, core.FLAC, ('title', 'album', 'artist', 'albumartist'))]:
            for enabled in (False, True):
                with self.subTest(container=container, enabled=enabled):
                    class Tag(cls):
                        def __init__(self): self.values = {}
                        def __setitem__(self, k, v): self.values[k] = v
                        def save(self): pass
                    tag = Tag()
                    with patch.dict(core.CONTAINER_MUTAGEN_MAPPING, {container: lambda path: tag}):
                        core.set_tags(Path('unused'), dash_track(), container, None, None, 1, normalize_titles=enabled)
                    title, album, artists, albumartists = ('LOVE-это любовь (Новая-версия)', 'Моя-любовь (Live-Mix)', ['А-Студио', 'X-Y'], ['A-B']) if enabled else ('LOVE — это любовь (НОВАЯ – ВЕРСИЯ)', 'МОЯ — ЛЮБОВЬ (LIVE - MIX)', ['А - СТУДИО', 'X — Y'], ['A – B'])
                    expected = ([title], [album], artists, albumartists) if container == core.Container.MP3 else (title, album, '; '.join(artists), '; '.join(albumartists)) if container == core.Container.MP4 else (title, album, artists, albumartists)
                    for key, value in zip(keys, expected):
                        actual = tag.values[key]
                        self.assertEqual(actual.text if container == core.Container.MP3 else actual, value)
