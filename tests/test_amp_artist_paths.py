import unittest
from pathlib import Path

from ymd import core
import test_artist_paths as fixtures
from test_artist_paths import artist


class TestAmpArtistPaths(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.TestArtistPaths()
        fixture.setUp()
        self.track = fixture.track

    def test_both_safe_normalized(self):
        self.assertEqual(core.prepare_base_path(Path('#track-artist - #track-artist-amp'), self.track, normalize_titles=True), Path('Nabaze_ Ireka - Nabaze & Ireka'))

    def test_both_unsafe(self):
        self.assertEqual(core.prepare_base_path(Path('#track-artist-amp - #track-artist'), self.track, True), Path('NABAZE & IREKA - NABAZE, IREKA'))

    def test_three_artists(self):
        self.track['artists'].append(artist('THIRD', 99))
        self.assertEqual(core.prepare_base_path(Path('#track-artist-amp'), self.track), Path('NABAZE & IREKA & THIRD'))

    def test_single_and_missing(self):
        for artists, expected in [([artist('NABAZE', 12)], 'NABAZE'), ([], 'None'), ([artist(None, 12), artist('IREKA', 34)], 'IREKA')]:
            with self.subTest(artists=artists):
                self.track['artists'] = artists
                self.assertEqual(core.prepare_base_path(Path('#track-artist-amp'), self.track), Path(expected))

    def test_embedded_comma_and_unsafe_characters(self):
        self.track['artists'] = [artist('A, B', 12), artist('C/D', 34)]
        self.assertEqual(core.prepare_base_path(Path('#track-artist-amp'), self.track), Path('A_ B & C_D'))
        self.assertEqual(core.prepare_base_path(Path('#track-artist-amp'), self.track, True), Path('A, B & C_D'))
