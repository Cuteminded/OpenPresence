import asyncio
import json
import struct
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch

from pypresence.exceptions import DiscordNotFound, InvalidID, InvalidPipe, PipeClosed, ResponseTimeout, ServerError

from openpresence.app import create_app
from openpresence.config import CONFIG
from openpresence.discord import _Presence, _WindowsPresence, create_discord_presence


class DiscordReconnectTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.first, self.second, self.third = Mock(), Mock(), Mock()
        clients = [self.first, self.second, self.third]
        self.create_client = stack.enter_context(patch("openpresence.discord._create_client", side_effect=clients))
        self.settings = stack.enter_context(patch("openpresence.discord.get_player_settings"))
        self.settings.return_value = ("123", False, 2)
        stack.enter_context(patch.dict(CONFIG["discord"], enabled=True, clear_on_pause=True))
        stack.enter_context(patch.dict("os.environ", DISCORD_CLIENT_ID="123"))
        stack.enter_context(patch("openpresence.playback.threading.Timer"))

    def test_scrobbler_retries_same_song_after_disconnect(self):
        app = create_app().test_client()
        self.first.update.side_effect = PipeClosed
        self.first.close.side_effect = BrokenPipeError
        song = {"parsed": {"track": "New song", "artist": "Artist"}}
        response = app.post("/scrobbler", json={"eventName": "nowPlaying", "data": {"song": song}})

        self.assertEqual(response.status_code, 200)
        self.first.loop.close.assert_called_once_with()
        self.second.connect.assert_called_once_with()
        self.second.update.assert_called_once_with(**self.first.update.call_args.kwargs)
        self.assertEqual(self.second.update.call_args.kwargs["details"], "New song")

    def test_offline_startup_retries_only_on_playback(self):
        self.first.connect.side_effect = DiscordNotFound
        self.second.connect.side_effect = DiscordNotFound
        app = create_app().test_client()
        app.post("/media", json={"state": "paused"})
        self.assertEqual(self.create_client.call_count, 1)
        app.post("/media", json={"state": "playing", "title": "Offline"})
        self.assertEqual(self.create_client.call_count, 2)
        app.post("/media", json={"state": "playing", "title": "Online"})
        self.third.connect.assert_called_once_with()
        self.assertEqual(self.third.update.call_args.kwargs["details"], "Online")

    def test_second_disconnect_waits_for_next_song(self):
        app = create_app().test_client()
        self.first.update.side_effect = PipeClosed
        self.second.update.side_effect = ResponseTimeout
        app.post("/media", json={"state": "playing"})
        self.assertEqual(self.create_client.call_count, 2)
        app.post("/media", json={"state": "playing", "title": "Next song"})
        self.assertEqual(self.third.update.call_args.kwargs["details"], "Next song")

    def test_broken_pipe_during_player_switch_does_not_block_new_player(self):
        app = create_app().test_client()
        self.first.clear.side_effect = PipeClosed
        self.settings.return_value = ("456", True, 2)
        app.post("/media", json={"state": "playing"})
        self.create_client.assert_called_with("456")
        self.second.update.assert_called_once()

    def test_rejected_activity_does_not_reconnect(self):
        self.first.update.side_effect = ServerError("Invalid activity")
        create_app().test_client().post("/media", json={"state": "playing"})
        self.create_client.assert_called_once_with("123")

    def test_invalid_id_still_fails_startup(self):
        self.first.connect.side_effect = InvalidID
        with self.assertRaisesRegex(RuntimeError, "Client ID is Invalid"):
            create_discord_presence()


class PresenceConnectionTests(unittest.TestCase):
    def test_failed_connection_closes_original_event_loop(self):
        client = _Presence("123")
        loop = client.loop
        client.handshake = AsyncMock(side_effect=DiscordNotFound)
        with self.assertRaises(DiscordNotFound):
            client.connect()
        self.assertTrue(loop.is_closed())


class WindowsPresenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_connects_to_next_pipe_when_first_handshake_closes(self):
        client = _WindowsPresence("123")
        first_writer, ready_writer = Mock(), Mock()

        async def open_pipe(path):
            if path == r"\\.\pipe\discord-ipc-0":
                self._set_pipe(client, first_writer)
            else:
                self._set_pipe(client, ready_writer, 1, {"evt": "READY"})

        client.create_reader_writer = AsyncMock(side_effect=open_pipe)
        await client.handshake()

        self.assertEqual([call.args[0] for call in client.create_reader_writer.await_args_list],[r"\\.\pipe\discord-ipc-0", r"\\.\pipe\discord-ipc-1"])
        first_writer.close.assert_called_once_with()
        ready_writer.close.assert_not_called()
        handshake = ready_writer.write.call_args.args[0]
        self.assertEqual(struct.unpack("<II", handshake[:8]), (0, len(handshake[8:])))
        self.assertEqual(json.loads(handshake[8:]), {"v": 1, "client_id": "123"})

    async def test_missing_first_pipe_still_connects(self):
        client = _WindowsPresence("123")

        async def open_pipe(path):
            if path == r"\\.\pipe\discord-ipc-0":
                raise InvalidPipe
            self._set_pipe(client, Mock(), 1, {"evt": "READY"})

        client.create_reader_writer = AsyncMock(side_effect=open_pipe)
        await client.handshake()

        self.assertEqual(client.create_reader_writer.await_count, 2)

    async def test_invalid_client_id_is_reported_without_trying_another_pipe(self):
        client = _WindowsPresence("123")
        writer = Mock()
        self._set_pipe(client, writer, 2, {"code": 4000, "message": "Invalid Client ID"})
        client.create_reader_writer = AsyncMock()

        with self.assertRaises(InvalidID):
            await client.handshake()

        client.create_reader_writer.assert_awaited_once()
        writer.close.assert_called_once_with()

    def _set_pipe(self, client, writer, opcode=None, response=None):
        reader = asyncio.StreamReader()
        if response is not None:
            payload = json.dumps(response).encode()
            reader.feed_data(struct.pack("<II", opcode, len(payload)) + payload)
        reader.feed_eof()
        client.sock_reader = reader
        client.sock_writer = writer
