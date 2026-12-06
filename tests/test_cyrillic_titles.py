import unittest
from pathlib import Path
from unittest.mock import patch
from ymd import core
from test_normalize_titles import sample, CREDITS


class TestCyrillicTitles(unittest.TestCase):
    def test_title_cases(self):
        for original, expected in [
            ('NEVER GONNA GIVE YOU UP', 'Never Gonna Give You Up'),
            ('the sound of silence', 'The Sound Of Silence'),
            ('НЕ ПЕРЕГИБАЙ', 'Не перегибай'),
            ('не перегибай', 'Не перегибай'),
            ('Рики-Тики-Тави', 'Рики-Тики-Тави'),
            ('моя Большая Любовь', 'Моя Большая Любовь'),
            ('я люблю ТЕБЯ', 'Я люблю ТЕБЯ'),
            ('МОЯ LOVE STORY', 'Моя love story'),
            ('Моя LOVE STORY', 'Моя LOVE STORY'),
            ('LOVE — это любовь', 'LOVE-это любовь'),
            ('100 ПРИЧИН', '100 Причин'),
            ('100 причин', '100 Причин'),
            ('«моя любовь»', '«Моя любовь»'),
            ('...я скучаю', '...Я скучаю'),
            ('ҐАНОК І ЇЖАК', 'Ґанок і їжак'),
            ('123', '123'), ('', ''),
        ]:
            with self.subTest(original=original):
                self.assertEqual(core.normalize_title(original), expected)

    def test_path_fields_independently(self):
        track = sample()
        track.update(title='НЕ ПЕРЕГИБАЙ', version='live mix')
        track.albums[0].update(title='МОЯ ЛЮБОВЬ', version='акустическая версия')
        pattern = Path('#title - #album')
        self.assertEqual(core.prepare_base_path(pattern, track, normalize_titles=True), Path('Не перегибай (Live Mix) - Моя любовь (Акустическая версия)'))
        self.assertEqual(core.prepare_base_path(pattern, track), Path('НЕ ПЕРЕГИБАЙ (live mix) - МОЯ ЛЮБОВЬ (акустическая версия)'))
        self.assertEqual(track.title, 'НЕ ПЕРЕГИБАЙ')
        self.assertEqual(track.albums[0].title, 'МОЯ ЛЮБОВЬ')

    def test_version_independent_from_english_title(self):
        track = sample()
        track.update(title='the best of you', version='НОВАЯ ВЕРСИЯ')
        self.assertEqual(core.prepare_base_path(Path('#title'), track, normalize_titles=True), Path('The Best Of You (Новая версия)'))

    def test_empty_title(self):
        track = sample()
        track.update(title=None, version='LIVE MIX')
        self.assertEqual(core.normalized_full_title(track), '')

    def test_tags_all_formats(self):
        for container, cls, title_key, album_key in [
            (core.Container.MP3, core.MP3, 'TIT2', 'TALB'),
            (core.Container.MP4, core.MP4, '\xa9nam', '\xa9alb'),
            (core.Container.FLAC, core.FLAC, 'title', 'album'),
        ]:
            for enabled in (False, True):
                with self.subTest(container=container, enabled=enabled):
                    class Tag(cls):
                        def __init__(self): self.values = {}
                        def __setitem__(self, k, v): self.values[k] = v
                        def save(self): pass
                    tag = Tag()
                    track = sample()
                    track.update(title='НЕ ПЕРЕГИБАЙ', version='НОВАЯ ВЕРСИЯ')
                    track.albums[0].update(title='Рики-Тики-Тави', version='акустическая версия')
                    with patch.dict(core.CONTAINER_MUTAGEN_MAPPING, {container: lambda path: tag}):
                        core.set_tags(Path('unused'), track, container, None, None, 1, credits=CREDITS, normalize_titles=enabled)
                    title = 'Не перегибай (Новая версия)' if enabled else 'НЕ ПЕРЕГИБАЙ (НОВАЯ ВЕРСИЯ)'
                    album = 'Рики-Тики-Тави (Акустическая версия)' if enabled else 'Рики-Тики-Тави (акустическая версия)'
                    for key, expected in [(title_key, title), (album_key, album)]:
                        value = tag.values[key]
                        self.assertEqual(value.text if container == core.Container.MP3 else value, [expected] if container == core.Container.MP3 else expected)
