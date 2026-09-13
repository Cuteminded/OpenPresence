import unittest
from unittest.mock import Mock, patch

from openpresence.app import create_app
from openpresence.config import CONFIG
from openpresence.media import MediaEvent, PlaybackState
from openpresence.playback import PlaybackSession


class PlaybackTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.timer_patch = patch("openpresence.playback.threading.Timer")
        self.timer_factory = self.timer_patch.start()
        self.addCleanup(self.timer_patch.stop)
        self.timer_factory.side_effect = lambda *args, **kwargs: Mock()
        self.presence = Mock()
        self.session = PlaybackSession(self.presence)
        self.playing = MediaEvent(state=PlaybackState.PLAYING)

    def fire_timeout(self, call):
        call.args[1](*call.kwargs["args"])

    def test_unknown_duration_clears_presence_after_ten_minutes(self):
        self.session.handle(self.playing)

        call = self.timer_factory.call_args
        self.assertEqual(call.args[0], 600)
        self.assertTrue(self.session.timer.daemon)
        self.session.timer.start.assert_called_once()
        self.presence.clear.assert_not_called()
        self.fire_timeout(call)
        self.presence.clear.assert_called_once()

    def test_timeout_uses_remaining_media_duration(self):
        for duration, position, expected in [(240, 0, 240), (240, 90, 150), (7200, 0, 7200), (240, 300, 0)]:
            with self.subTest(duration=duration, position=position):
                self.session.handle(MediaEvent(
                    state=PlaybackState.PLAYING, duration=duration, position=position,
                ))
                self.assertEqual(self.timer_factory.call_args.args[0], expected)

    def test_invalid_duration_uses_fallback(self):
        for duration in [0, -10, float("nan"), float("inf")]:
            with self.subTest(duration=duration):
                self.session.handle(MediaEvent(state=PlaybackState.PLAYING, duration=duration))
                self.assertEqual(self.timer_factory.call_args.args[0], 600)

    def test_new_position_recalculates_timeout(self):
        self.session.handle(MediaEvent(state=PlaybackState.PLAYING, duration=240))
        old_call = self.timer_factory.call_args
        self.session.handle(MediaEvent(state=PlaybackState.PLAYING, duration=240, position=180))

        self.assertEqual(self.timer_factory.call_args.args[0], 60)
        self.fire_timeout(old_call)
        self.presence.clear.assert_not_called()
        self.fire_timeout(self.timer_factory.call_args)
        self.presence.clear.assert_called_once()

    def test_new_data_resets_timeout_and_ignores_old_callback(self):
        self.session.handle(self.playing)
        old_call = self.timer_factory.call_args
        old_timer = self.session.timer

        self.session.handle(self.playing)

        old_timer.cancel.assert_called_once()
        self.fire_timeout(old_call)
        self.presence.clear.assert_not_called()
        self.fire_timeout(self.timer_factory.call_args)
        self.presence.clear.assert_called_once()

    def test_stop_cancels_timeout(self):
        self.session.handle(self.playing)
        old_call = self.timer_factory.call_args
        with patch.dict(CONFIG["discord"], {"clear_on_pause": True}):
            self.session.handle(MediaEvent(state=PlaybackState.STOPPED))

        self.fire_timeout(old_call)
        self.presence.clear.assert_called_once()
        self.assertIsNone(self.session.timer)

    def test_pause_without_clearing_still_expires(self):
        self.session.handle(self.playing)
        with patch.dict(CONFIG["discord"], {"clear_on_pause": False}):
            self.session.handle(MediaEvent(state=PlaybackState.PAUSED))

        self.presence.clear.assert_not_called()
        self.fire_timeout(self.timer_factory.call_args)
        self.presence.clear.assert_called_once()

    def test_playback_resumes_after_expiration(self):
        self.session.handle(self.playing)
        self.fire_timeout(self.timer_factory.call_args)
        self.session.handle(self.playing)

        self.assertEqual(self.presence.update.call_count, 2)
        self.assertIsNotNone(self.session.timer)

    def test_failed_clear_retries(self):
        self.session.handle(self.playing)
        self.presence.clear.side_effect = [RuntimeError("Disconnected"), None]
        self.fire_timeout(self.timer_factory.call_args)

        self.assertEqual(self.timer_factory.call_args.args[0], 60)
        self.fire_timeout(self.timer_factory.call_args)
        self.assertEqual(self.presence.clear.call_count, 2)

    def test_invalid_media_does_not_extend_timeout(self):
        client = create_app(self.presence).test_client()
        client.post("/media", json={"state": "playing"})
        response = client.post("/media", json={"state": "invalid"})

        self.assertEqual(response.status_code, 400)
        self.timer_factory.assert_called_once()
        self.fire_timeout(self.timer_factory.call_args)
        self.presence.clear.assert_called_once()


if __name__ == "__main__":
    unittest.main()
