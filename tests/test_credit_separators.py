import unittest
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from test_credit_paths import make_track
from ymd import core, cli


class TestCreditSeparators(unittest.TestCase):
    def test_all_variants(self):
        pattern = Path('#writer - #writer-amp - #writer-semicolon - #composer-amp - #composer-semicolon - #lyricist-amp - #lyricist-semicolon')
        credits = {'composer': 'A, B', 'lyricist': 'C, D'}
        for unsafe in (False, True):
            with self.subTest(unsafe=unsafe):
                self.assertEqual(str(core.prepare_base_path(pattern, make_track(), unsafe, credits)), ('A, B' if unsafe else 'A_ B') + ' - A & B - A;B - A & B - A;B - C & D - C;D')

    def test_normalize_and_spaces(self):
        credits = {'composer': 'ИВАНОВ ИВАН,  петров пётр, СИДОРОВ', 'lyricist': ' alice , bob '}
        self.assertEqual(str(core.prepare_base_path(Path('#writer-semicolon - #lyricist-amp'), make_track(), credits=credits, normalize_titles=True)), 'Иванов Иван;Петров Пётр;Сидоров - Alice & Bob')

    def test_single_and_missing(self):
        pattern = Path('Song [#writer-amp] [#composer-semicolon] [#lyricist-semicolon]')
        self.assertEqual(str(core.prepare_base_path(pattern, make_track())), 'Song [] [] []')
        self.assertEqual(str(core.prepare_base_path(pattern, make_track(), credits={'composer':'A'})), 'Song [A] [A] []')

    def test_clean_individual_names(self):
        credits = {'composer': 'A/B, C:D'}
        self.assertEqual(str(core.prepare_base_path(Path('#writer-semicolon'), make_track(), credits=credits)), 'A_B;C_D')
        self.assertEqual(str(core.prepare_base_path(Path('#writer-semicolon'), make_track(), True, credits)), 'A_B;C:D')

    def test_metadata_not_reexpanded(self):
        credits = {'composer': '#title, #lyricist-semicolon'}
        self.assertEqual(str(core.prepare_base_path(Path('#writer-amp'), make_track(), True, credits)), '#title & #lyricist-semicolon')

    def test_cli_queries_once_for_new_placeholders(self):
        for placeholder in ('#writer-semicolon', '#composer-amp', '#lyricist-semicolon'):
            for flag in (False, True):
                with self.subTest(placeholder=placeholder, flag=flag), tempfile.TemporaryDirectory() as tmp:
                    track = make_track()
                    client = track.client
                    client.tracks.return_value = [track]
                    argv = ['ymd', '--token', 'test', '--track-id', '123', '--dir', tmp, '--path-pattern', placeholder]
                    if flag:
                        argv.append('--add-credits')
                    credits = {'composer': 'A, B', 'lyricist': 'C, D'}
                    info = SimpleNamespace(bitrate=128, file_format=SimpleNamespace(codec=SimpleNamespace(name='MP3')))
                    with patch.object(sys, 'argv', argv), patch.object(core, 'init_client', return_value=client), patch.object(core, 'fetch_track_credits', return_value=credits) as fetch, patch.object(core, 'to_downloadable_track', side_effect=lambda t,q,p: core.DownloadableTrack(info,p,t)) as convert, patch.object(core, 'download_track') as download:
                        cli.main()
                        fetch.assert_called_once_with(client, track.id)
                        self.assertEqual(convert.call_args.args[2].name, {'#writer-semicolon':'A;B', '#composer-amp':'A & B', '#lyricist-semicolon':'C;D'}[placeholder])
                        self.assertEqual(download.call_args.kwargs['track_info'].credits, credits)
                        self.assertEqual(download.call_args.kwargs['add_credits'], flag)
