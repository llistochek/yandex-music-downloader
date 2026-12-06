import unittest
from pathlib import Path
from types import SimpleNamespace

from test_credit_paths import make_track
from ymd import core


class TestSinglePassPaths(unittest.TestCase):
    def test_artist_metadata_is_not_a_template(self):
        track = make_track()
        track['artists'] = [SimpleNamespace(name='Artist #title #year', id=12)]
        self.assertEqual(
            core.prepare_base_path(Path('#track-artist - #title'), track, True),
            Path('Artist #title #year - Song'),
        )

    def test_title_metadata_is_not_a_template(self):
        track = make_track()
        track['title'] = 'Song #year #album #writer'
        self.assertEqual(
            core.prepare_base_path(Path('#title - #year'), track, True),
            Path('Song #year #album #writer - None'),
        )

    def test_longest_placeholders_and_repetition(self):
        track = make_track()
        track['artists'].append(SimpleNamespace(name='Second', id=13))
        self.assertEqual(
            core.prepare_base_path(
                Path('#track-artist-amp - #track-artist-semicolon - #track-artist - #title - #title'),
                track, True,
            ),
            Path('Artist & Second - Artist;Second - Artist, Second - Song - Song'),
        )

    def test_credit_values_not_reinterpreted(self):
        self.assertEqual(
            core.prepare_base_path(
                Path('#writer - #writer-semicolon - #title'), make_track(), True,
                credits={'composer': 'A #title, B #year'},
            ),
            Path('A #title, B #year - A #title;B #year - Song'),
        )

    def test_safe_cleanup_and_missing_credit(self):
        track = make_track()
        track['title'] = 'Song #year'
        self.assertEqual(
            core.prepare_base_path(Path('#writer/#title - #unknown'), track),
            Path('Автор не заполнен', 'Song _year - #unknown'),
        )

    def test_prefix_and_literal_suffix_compatibility(self):
        self.assertEqual(
            core.prepare_base_path(Path('#title-extra - #unknown - #number-padded'), make_track()),
            Path('Song-extra - #unknown - None'),
        )
