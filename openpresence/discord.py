import asyncio
import json
import os
import struct
import sys
import threading
import time
from urllib.parse import quote, urlencode, urlparse

from pypresence import Presence
from pypresence.exceptions import ConnectionTimeout, DiscordError, DiscordNotFound, InvalidID, InvalidPipe, PipeClosed, ResponseTimeout
from pypresence.types import ActivityType, StatusDisplayType

from openpresence.config import CONFIG, get_player_settings
from openpresence.media import MediaEvent

CONNECTION_ERRORS = (DiscordNotFound, InvalidPipe, PipeClosed, ConnectionTimeout, ResponseTimeout, OSError, EOFError)


class _Presence(Presence):
    def connect(self) -> None:
        # pypresence.connect() replaces the event loop created by its constructor.
        try:
            self.loop.run_until_complete(self.handshake())
        except Exception:
            self.loop.close()
            raise


class _WindowsPresence(_Presence):
    async def handshake(self) -> None:
        # Phoenix can reject pypresence's read-only probe before the RPC connection.
        connection_error = DiscordNotFound()
        for index in range(10):
            try:
                await self._handshake_on_pipe(rf"\\.\pipe\discord-ipc-{index}")
            except InvalidPipe:
                continue
            except (OSError, EOFError, asyncio.TimeoutError, ConnectionTimeout) as error:
                connection_error = error
            else:
                return
        raise connection_error

    async def _handshake_on_pipe(self, path: str) -> None:
        await self.create_reader_writer(path)
        try:
            self.send_data(0, {"v": 1, "client_id": self.client_id})
            await asyncio.wait_for(self._read_ready(), self.response_timeout)
        except BaseException:
            self.sock_writer.close()
            self.sock_writer = None
            self.sock_reader = None
            raise

    async def _read_ready(self) -> None:
        opcode, size = struct.unpack("<II", await self.sock_reader.readexactly(8))
        response = json.loads(await self.sock_reader.readexactly(size))
        if "code" in response:
            if response["message"] == "Invalid Client ID":
                raise InvalidID
            raise DiscordError(response["code"], response["message"])
        if opcode != 1 or response.get("evt") != "READY":
            raise InvalidPipe


def _create_client(client_id: str) -> Presence:
    client_type = _WindowsPresence if sys.platform == "win32" else _Presence
    return client_type(client_id)


class DiscordPresence:
    def __init__(self, client_id: str) -> None:
        self.client_id = client_id
        self.client: Presence | None = None
        self.lock = threading.Lock()

    def connect(self) -> None:
        with self.lock:
            self._ensure_connected()

    def update(self, event: MediaEvent) -> None:
        client_id, custom_client, activity_type = get_player_settings(event.source_name)
        presence = build_presence(event, activity_type, custom_client)
        with self.lock:
            if client_id != self.client_id:
                self._clear_if_connected()
                self._disconnect()
                self.client_id = client_id
            for attempt in range(2):
                client = self._ensure_connected()
                try:
                    client.update(**presence)
                    return
                except CONNECTION_ERRORS:
                    self._disconnect()
                    if attempt:
                        raise

    def clear(self) -> None:
        with self.lock:
            self._clear_if_connected()

    def _ensure_connected(self) -> Presence:
        if self.client is None:
            client = _create_client(self.client_id)
            client.connect()
            self.client = client
        return self.client

    def _clear_if_connected(self) -> None:
        if self.client is not None:
            try:
                self.client.clear()
            except CONNECTION_ERRORS:
                self._disconnect()

    def _disconnect(self) -> None:
        if self.client is not None:
            client, self.client = self.client, None
            try:
                client.close()
            except CONNECTION_ERRORS:
                client.loop.close()


def build_presence(event: MediaEvent, activity_type: int, custom_client: bool) -> dict:
    started_at = int((event.timestamp or time.time()) - event.position)
    presence = {
        "activity_type": ActivityType(activity_type),
        "details": event.title,
        "state": event.artist,
        "large_text": event.album or event.title,
        "start": started_at,
    }
    if activity_type == ActivityType.LISTENING:
        presence["status_display_type"] = StatusDisplayType.STATE
    if event.duration:
        presence["end"] = int(started_at + event.duration)
    if event.artwork_url:
        presence["large_image"] = event.artwork_url
    if event.source_url and not custom_client:
        domain = urlparse(event.source_url).hostname
        if domain:
            presence["small_image"] = f"https://www.google.com/s2/favicons?sz=64&domain={quote(domain)}"
            presence["small_text"] = event.source_name
    if event.media_url:
        presence["buttons"] = [{"label": event.media_label, "url": event.media_url}]
    else:
        presence["buttons"] = [{"label": event.media_label, "url": _youtube_search_url(event)}]
    return presence


def create_discord_presence() -> DiscordPresence | None:
    discord_config = CONFIG["discord"]
    if not discord_config["enabled"]:
        return None
    client_id = os.getenv("DISCORD_CLIENT_ID") or discord_config["client_id"]
    if not client_id:
        print("Discord client ID is not configured, Rich Presence is disabled")
        return None
    discord = DiscordPresence(client_id)
    try:
        discord.connect()
    except CONNECTION_ERRORS as error:
        print(f"Discord unavailable, will retry on playback: {error}")
    except Exception as error:
        raise RuntimeError(f"Could not connect to Discord: {error}") from error
    else:
        print("Connected to Discord")
    return discord


def _youtube_search_url(event: MediaEvent) -> str:
    return f"https://www.youtube.com/results?{urlencode({'search_query': f'{event.title} - {event.artist}'})}"
