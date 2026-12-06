import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ymd import core


class TestCreditRetries(unittest.TestCase):
    def make_client(self, retries, outcomes):
        request = Mock()
        original = Mock(side_effect=outcomes)
        request._request_wrapper = original
        client = Mock(request=request)
        client.init.return_value = client
        client.tracks_credits.side_effect = lambda _: request._request_wrapper()
        with patch.object(core, 'Client', return_value=client):
            core.init_client('token', 20, retries, 5)
        request.set_timeout.assert_called_once_with(20)
        return client, original

    def test_optional_retry_cap(self):
        for retries in (0, 20):
            with self.subTest(retries=retries):
                response = SimpleNamespace(credits=[])
                client, original = self.make_client(
                    retries, [core.NetworkError('offline')] * 4 + [response]
                )
                with patch.object(core.time, 'sleep') as sleep:
                    self.assertEqual(core.fetch_track_credits(client, '123'), {})
                    self.assertEqual(original.call_count, 3)
                    self.assertEqual(sleep.call_count, 2)
                    sleep.assert_called_with(5)

    def test_smaller_configured_limit(self):
        client, original = self.make_client(
            1, [core.NetworkError('offline')] * 3
        )
        with patch.object(core.time, 'sleep') as sleep:
            self.assertEqual(core.fetch_track_credits(client, '123'), {})
        self.assertEqual(original.call_count, 2)
        self.assertEqual(sleep.call_count, 1)

    def test_success_on_retry(self):
        response = SimpleNamespace(credits=[
            SimpleNamespace(title='Автор музыки', value='Author')
        ])
        client, original = self.make_client(
            0, [core.NetworkError('offline')] * 2 + [response]
        )
        with patch.object(core.time, 'sleep'):
            self.assertEqual(core.fetch_track_credits(client, '123'),
                             {'composer': 'Author'})
        self.assertEqual(original.call_count, 3)

    def test_mandatory_requests_keep_original_policy_after_failure(self):
        for retries in (0, 4):
            with self.subTest(retries=retries):
                response = SimpleNamespace(credits=[])
                client, original = self.make_client(
                    retries, [core.NetworkError('offline')] * 3
                    + [core.NetworkError('offline')] * 4 + [response]
                )
                with patch.object(core.time, 'sleep'):
                    self.assertEqual(core.fetch_track_credits(client, '123'), {})
                    self.assertEqual(original.call_count, 3)
                    self.assertIs(client.request._request_wrapper(), response)
                self.assertEqual(original.call_count, 8)

    def test_policy_restored_after_success(self):
        response = SimpleNamespace(credits=[])
        client, original = self.make_client(
            0, [response] + [core.NetworkError('offline')] * 4 + [response]
        )
        with patch.object(core.time, 'sleep'):
            self.assertEqual(core.fetch_track_credits(client, '123'), {})
            self.assertIs(client.request._request_wrapper(), response)
        self.assertEqual(original.call_count, 6)

    def test_non_network_error_not_retried(self):
        client, original = self.make_client(0, [RuntimeError('unexpected')])
        with patch.object(core.time, 'sleep') as sleep:
            self.assertEqual(core.fetch_track_credits(client, '123'), {})
        self.assertEqual(original.call_count, 1)
        sleep.assert_not_called()
