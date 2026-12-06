
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from ymd.core import fetch_track_credits


def credit(title, value):
    return SimpleNamespace(title=title, value=value)


class TestTrackCredits(unittest.TestCase):

    def setUp(self):
        self.client = Mock()

    def test_single_authors(self):
        self.client.tracks_credits.return_value = SimpleNamespace(
            credits=[
                credit("Исполнитель", "NABAZE, IREKA"),
                credit("Автор музыки", "кривенко родион валериевич"),
                credit("Автор текста", "Задорожняя Наталия Александровна"),
                credit("Лейбл", "A+"),
            ]
        )

        result = fetch_track_credits(self.client, "123")

        self.assertEqual(
            result,
            {
                "composer": "кривенко родион валериевич",
                "lyricist": "Задорожняя Наталия Александровна",
            },
        )

        self.client.tracks_credits.assert_called_once_with("123")

    def test_multiple_authors(self):
        composers = (
            "Даниил Маратович Залялиев, "
            "Арутюн Артакович Тамамян, "
            "Даниил Фуадович Дохов"
        )

        self.client.tracks_credits.return_value = SimpleNamespace(
            credits=[
                credit("Автор музыки", composers),
                credit("Автор текста", "Дарья Михайловна Боровик"),
            ]
        )

        result = fetch_track_credits(self.client, "123")

        self.assertEqual(result["composer"], composers)
        self.assertEqual(
            result["lyricist"],
            "Дарья Михайловна Боровик",
        )

    def test_missing_authors(self):
        self.client.tracks_credits.return_value = SimpleNamespace(
            credits=[
                credit("Исполнитель", "Вавян и Белые Тени"),
                credit("Лейбл", "Bhrecords"),
            ]
        )

        self.assertEqual(
            fetch_track_credits(self.client, "123"), {}
        )

    def test_empty_response(self):
        self.client.tracks_credits.return_value = None

        self.assertEqual(
            fetch_track_credits(self.client, "123"), {}
        )

    def test_api_error(self):
        self.client.tracks_credits.side_effect = RuntimeError(
            "API unavailable"
        )

        self.assertEqual(
            fetch_track_credits(self.client, "123"), {}
        )


if __name__ == "__main__":
    unittest.main()
