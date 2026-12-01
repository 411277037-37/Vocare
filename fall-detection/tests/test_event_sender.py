import unittest
from unittest.mock import Mock, patch

import ai_event_sender


class EventSenderTests(unittest.TestCase):
    def setUp(self):
        ai_event_sender._last_event_times.clear()

    @patch("ai_event_sender.requests.post")
    @patch("ai_event_sender.time.monotonic")
    def test_failed_event_is_not_put_on_full_cooldown(self, monotonic, post):
        monotonic.side_effect = [100, 101]
        post.side_effect = [
            Mock(status_code=500, text="error"),
            Mock(status_code=201, text="ok"),
        ]

        first = ai_event_sender.send_event_to_backend(event_type="疑似跌倒")
        second = ai_event_sender.send_event_to_backend(event_type="疑似跌倒")

        self.assertFalse(first)
        self.assertTrue(second)
        self.assertEqual(post.call_count, 2)

    def test_audio_path_cannot_escape_generated_audio_directory(self):
        self.assertIsNone(ai_event_sender.get_local_audio_path("/../../etc/hosts"))


if __name__ == "__main__":
    unittest.main()

