import math
import threading

from openpresence.config import CONFIG
from openpresence.discord import DiscordPresence
from openpresence.media import MediaEvent, PlaybackState


class PlaybackSession:
    INACTIVITY_SECONDS = 10 * 60

    def __init__(self, discord: DiscordPresence | None) -> None:
        self.discord = discord
        self.lock = threading.Lock()
        self.timer: threading.Timer | None = None
        self.generation = 0

    def handle(self, event: MediaEvent) -> None:
        if self.discord is None:
            return
        with self.lock:
            self._cancel_timeout()
            print(f"[{event.state.value}] for {event.source_name}: {event.title} by {event.artist}")
            try:
                if event.state == PlaybackState.PLAYING:
                    self.discord.update(event)
                    self._schedule_timeout(self._remaining_seconds(event))
                elif CONFIG["discord"]["clear_on_pause"]:
                    self.discord.clear()
                else:
                    self._schedule_timeout(self._remaining_seconds(event))
            except Exception as error:
                print(f"Discord Rich Presence update failed: {error}")
                self._clear_presence()

    def _remaining_seconds(self, event: MediaEvent) -> float:
        if event.duration is None or not math.isfinite(event.duration) or event.duration <= 0:
            return self.INACTIVITY_SECONDS
        position = max(0, event.position) if math.isfinite(event.position) else 0
        return max(0, event.duration - position)

    def _cancel_timeout(self) -> None:
        self.generation += 1
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def _schedule_timeout(self, seconds: float) -> None:
        self.timer = threading.Timer(seconds, self._expire, args=(self.generation,))
        self.timer.daemon = True
        self.timer.start()

    def _expire(self, generation: int) -> None:
        with self.lock:
            if generation != self.generation:
                return
            self.timer = None
            self._clear_presence()

    def _clear_presence(self) -> None:
        try:
            self.discord.clear()
        except Exception as error:
            print(f"Could not clear Discord Rich Presence: {error}")
            self._schedule_timeout(60)
