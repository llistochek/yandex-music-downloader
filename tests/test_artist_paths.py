import unittest
from pathlib import Path
from types import SimpleNamespace

from ymd import core
from test_credit_paths import make_track, Track


def artist(name, id):
    return SimpleNamespace(name=name, id=id)


class TestArtistPaths(unittest.TestCase):
    def setUp(self):
        self.track = make_track()
        self.track["artists"] = [artist("NABAZE", 12), artist("IREKA", 34)]
        self.track['albums'] = [Track(id=56, title='Compilation', version=None,
                                      year=2026, track_position=None,
                                      artists=[artist('Various Artists', 78), artist('Other', 90)],
                                      volumes=None)]

    def test_multiple_track_artists_safe(self):
        self.assertEqual(core.prepare_base_path(Path('#track-artist'), self.track),
                         Path('NABAZE_ IREKA'))

    def test_multiple_track_artists_unsafe(self):
        self.assertEqual(core.prepare_base_path(Path('#track-artist'), self.track, True),
                         Path('NABAZE, IREKA'))

    def test_album_independent_and_first_id(self):
        self.assertEqual(core.prepare_base_path(Path('#track-artist - #album-artist - #artist-id'), self.track, True),
                         Path('NABAZE, IREKA - Various Artists, Other - 12'))

    def test_missing_artists_preserve_old_fallback(self):
        self.track['artists'] = []
        self.track['albums'][0]['artists'] = []
        self.assertEqual(core.prepare_base_path(Path('#track-artist - #album-artist - #artist-id'), self.track),
                         Path('None - None - None'))

    def test_single_artist_and_credits(self):
        self.track['artists'] = [artist('NABAZE', 12)]
        self.assertEqual(core.prepare_base_path(Path('#track-artist - #artist-id - #writer'), self.track,
                                               credits={'composer': 'A, B'}),
                         Path('NABAZE - 12 - A_ B'))

    def test_unnamed_artist(self):
        self.track['artists'] = [artist(None, 12), artist('IREKA', 34)]
        self.assertEqual(core.prepare_base_path(Path('#track-artist - #artist-id'), self.track),
                         Path('IREKA - 12'))
