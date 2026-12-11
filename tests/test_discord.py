import asyncio
import json
import struct
import unittest
from unittest.mock import AsyncMock, Mock

from pypresence.exceptions import InvalidID, InvalidPipe

from openpresence.discord import _WindowsPresence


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
