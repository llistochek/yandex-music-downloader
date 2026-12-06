import unittest
from pathlib import Path
from unittest.mock import patch

from ymd import core
from test_credit_paths import make_track


class TestPlatformPathLength(unittest.TestCase):
    def path(self, platform, value, encoding='utf-8', pattern='#writer'):
        with patch.object(core.sys, 'platform', platform), patch.object(core.sys, 'getfilesystemencoding', return_value=encoding):
            return core.prepare_base_path(Path(pattern), make_track(), True, credits={'composer': value})

    def test_windows_cyrillic(self):
        self.assertEqual(str(self.path('win32', 'Я' * 250)), 'Я' * 250)

    def test_windows_over_limit(self):
        self.assertEqual(str(self.path('win32', 'Я' * 400)), 'Я' * 250)

    def test_windows_surrogate_pair_boundary(self):
        self.assertEqual(str(self.path('win32', 'A' * 249 + '😀')), 'A' * 249)
        self.assertEqual(str(self.path('win32', '😀' * 126)), '😀' * 125)

    def test_non_windows_unchanged(self):
        for platform in ('linux', 'darwin'):
            self.assertEqual(str(self.path(platform, 'Я' * 400)), 'Я' * 125)
        self.assertEqual(str(self.path('linux', 'Я' * 400, 'cp1251')), 'Я' * 250)

    def test_each_component(self):
        result = self.path('win32', 'Я' * 260, pattern='#writer/#writer')
        self.assertEqual(result.parts, ('Я' * 250, 'Я' * 250))

    def test_windows_real_example(self):
        value = 'Даша Боровик [Даша Боровик] - Таро - Таро - 2026 - [Даниил Маратович Залялиев;Арутюн Артакович Тамамян;Даниил Фуадович Дохов] - [Дарья Михайловна Боровик]'
        self.assertEqual(str(self.path('win32', value)), value)
