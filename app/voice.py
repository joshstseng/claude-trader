"""Uri's voice (Ask Uri, part 1 of voice): when the owner talks to Uri while sitting in a voice channel, Uri joins it and
reads his reply aloud, as well as posting it. Free Microsoft voice through edge-tts (en-GB-RyanNeural). Uri only speaks;
he doesn't listen (that's the later, paid part).

    joins       when the owner messages Uri from inside a voice channel, or says "join voice"
    leaves      when the owner leaves that channel, after IDLE_S without speaking, or on "leave voice"
    stops       "stop talking" / "be quiet" cuts the current reply short
Needs ffmpeg and libopus on the server (Dockerfile) and Uri's Connect + Speak permissions in the voice channel.
Nothing here ever blocks or breaks the text reply.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile

log = logging.getLogger(__name__)
VOICE = "en-GB-RyanNeural"
RATE = "+5%"
# The voices you can pick by name ("use the Thomas voice"). Changes are saved (fleet key uri_voice) and survive restarts.
VOICES = {
    "ryan": ("en-GB-RyanNeural", "British, calm and professional (default)"),
    "thomas": ("en-GB-ThomasNeural", "British, friendly"),
    "sonia": ("en-GB-SoniaNeural", "British, female"),
    "libby": ("en-GB-LibbyNeural", "British, female, bright"),
    "andrew": ("en-US-AndrewNeural", "American, warm and confident"),
    "christopher": ("en-US-ChristopherNeural", "American, authoritative"),
    "guy": ("en-US-GuyNeural", "American, energetic"),
    "eric": ("en-US-EricNeural", "American, measured"),
    "brian": ("en-US-BrianNeural", "American, casual"),
    "aria": ("en-US-AriaNeural", "American, female, confident"),
    "jenny": ("en-US-JennyNeural", "American, female, warm"),
    "emma": ("en-US-EmmaNeural", "American, female, cheerful"),
}
DEFAULTS = {"voice": "ryan", "rate": 5, "pitch": 0}          # rate in %, pitch in Hz
RATE_RANGE, PITCH_RANGE = (-30, 40), (-20, 20)


def settings_from(raw: str | None) -> dict:
    import json
    try:
        got = json.loads(raw) if raw else {}
    except ValueError:
        got = {}
    out = {**DEFAULTS, **{k: v for k, v in got.items() if k in DEFAULTS}}
    if out["voice"] not in VOICES:
        out["voice"] = DEFAULTS["voice"]
    return out


def adjust(cur: dict, change: str) -> dict:
    """Apply a spoken-style change: set:<name>, faster, slower, deeper, higher, reset."""
    new = dict(cur)
    if change == "reset":
        return dict(DEFAULTS)
    if change.startswith("set:"):
        new["voice"] = change[4:]
    elif change in ("faster", "slower"):
        new["rate"] = max(RATE_RANGE[0], min(RATE_RANGE[1], new["rate"] + (10 if change == "faster" else -10)))
    elif change in ("deeper", "higher"):
        new["pitch"] = max(PITCH_RANGE[0], min(PITCH_RANGE[1], new["pitch"] + (5 if change == "higher" else -5)))
    return new


def describe(st: dict) -> str:
    name = st["voice"]
    rate = "normal speed" if st["rate"] == DEFAULTS["rate"] else f"speed {st['rate']:+d}%"
    pitch = "normal pitch" if st["pitch"] == 0 else f"pitch {st['pitch']:+d} Hz"
    return f"**{name.capitalize()}** ({VOICES[name][1]}), {rate}, {pitch}"


def voices_text() -> str:
    return ("Here are the voices I can use, sir. Say **use the <name> voice** to switch:\n"
            + "\n".join(f"• **{n.capitalize()}**: {d}" for n, (_, d) in VOICES.items())
            + "\nYou can also say **speak faster / slower**, **deeper / higher voice**, or **reset your voice**.")
IDLE_S = 600
MAX_CHARS = 700

EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍]")


def speech_text(text: str) -> str:
    """Discord text -> something that sounds natural read aloud."""
    lines = []
    for line in text.splitlines():
        if line.startswith("-#"):
            continue                                   # small print stays in the chat
        lines.append(line)
    t = "\n".join(lines)
    t = re.sub(r"<@!?\d+>", "", t)
    t = re.sub(r"https?://\S+", "", t)
    t = EMOJI.sub("", t)
    t = t.replace("**", "").replace("`", "").replace("•", "").replace("·", ",")
    t = re.sub(r"\+\$([\d,]+\.?\d*)", r"up $\1", t)
    t = re.sub(r"[−-]\$([\d,]+\.?\d*)", r"down $\1", t)
    t = re.sub(r"\bP\s*&\s*L\b", "P and L", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s*bp\b", r"\1 basis points", t)
    t = re.sub(r"\bQQQ\b", "Q Q Q", t)
    t = re.sub(r"\bVIX\b", "the VIX", t).replace("the the VIX", "the VIX")
    t = re.sub(r"\bET\b", "Eastern", t)
    t = re.sub(r"\s*\n\s*", ". ", t)
    t = re.sub(r"\.\s*\.", ".", t)
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r",\s*,", ",", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" .,;")
    if len(t) > MAX_CHARS:
        cut = t[:MAX_CHARS].rsplit(". ", 1)[0]
        t = cut + ". The rest is in the chat, sir"
    return t + "." if t and t[-1] not in ".!?" else t


async def synthesize(text: str, path: str, st: dict | None = None) -> None:
    import edge_tts
    st = st or DEFAULTS
    await edge_tts.Communicate(text, VOICES[st["voice"]][0], rate=f"{st['rate']:+d}%", pitch=f"{st['pitch']:+d}Hz").save(path)


class Voice:
    """One voice connection in the owner's server."""

    def __init__(self, client, owner_id: int, store=None):
        self.client, self.owner_id, self.store = client, owner_id, store   # store: fleet settings (fleet/set_fleet)
        self.vc = None
        self.last_packets = 0
        self._idle: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def settings(self) -> dict:
        try:
            return settings_from(self.store.fleet("uri_voice") if self.store else None)
        except Exception:  # noqa: BLE001
            return dict(DEFAULTS)

    def change(self, change: str) -> dict:
        import json
        new = adjust(self.settings(), change)
        if self.store:
            self.store.set_fleet("uri_voice", json.dumps(new))
        return new

    def owner_channel(self, guild):
        """The voice channel the owner is sitting in, or None."""
        if guild is None:
            return None
        for ch in list(guild.voice_channels) + list(getattr(guild, "stage_channels", [])):
            if self.owner_id in ch.voice_states:
                return ch
        return None

    async def join(self, channel) -> bool:
        try:
            existing = getattr(channel.guild, "voice_client", None)   # a connection we lost track of (e.g. after leave/join)
            if existing is not None and existing is not self.vc:
                if existing.is_connected():
                    self.vc = existing
                else:
                    await existing.disconnect(force=True)
            if self.vc and self.vc.is_connected():
                if self.vc.channel.id != channel.id:
                    await self.vc.move_to(channel)
            else:
                self.vc = await channel.connect(self_deaf=True)
            return True
        except Exception:  # noqa: BLE001
            log.warning("couldn't join the voice channel", exc_info=True)
            return False

    async def leave(self) -> bool:
        was = bool(self.vc and self.vc.is_connected())
        if self.vc is not None:
            try:
                await self.vc.disconnect(force=True)
            except Exception:  # noqa: BLE001
                log.warning("couldn't leave the voice channel", exc_info=True)
        self.vc = None
        return was

    def encryption_state(self) -> dict:
        """Discord's end-to-end voice encryption (DAVE) for this connection. Audio sent before it's ready is dropped by
        listeners' clients, though the speaking light still shows."""
        conn = getattr(self.vc, "_connection", None) if self.vc else None
        version = getattr(conn, "dave_protocol_version", 0) if conn else 0
        session = getattr(conn, "dave_session", None) if conn else None
        ready = bool(conn) and (version == 0 or bool(getattr(conn, "can_encrypt", False)))
        return {"connected": bool(self.vc and self.vc.is_connected()), "channel": getattr(getattr(self.vc, "channel", None), "name", None),
                "dave_version": version, "session": session is not None, "ready": ready}

    async def wait_ready(self, timeout: float = 8.0) -> bool:
        end = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < end:
            if self.encryption_state()["ready"]:
                return True
            await asyncio.sleep(0.25)
        return self.encryption_state()["ready"]

    def check_text(self) -> str:
        st = self.encryption_state()
        if not st["connected"]:
            return "I'm not connected to a voice channel right now, sir. Join one and say **join voice**, then ask me again."
        enc = ("not used on this channel" if st["dave_version"] == 0 else
               "ready" if st["ready"] else "**not ready**: listeners won't hear me until it is")
        return (f"Voice check, sir: connected to **{st['channel']}** · Discord voice encryption (protocol v{st['dave_version']}): {enc}"
                + f" · last reply sent {self.last_packets} audio packets.")

    def stop(self) -> bool:
        if self.vc and self.vc.is_playing():
            self.vc.stop()
            return True
        return False

    async def say(self, channel, text: str, notify=None) -> None:
        """Join the owner's channel if needed and read text aloud. Errors are logged, never raised.
        notify(text): optional, for telling the owner in chat when the voice can't be heard."""
        spoken = speech_text(text)
        if not spoken:
            return
        async with self._lock:
            if not await self.join(channel):
                return
            if not await self.wait_ready():
                st = self.encryption_state()
                log.warning("voice: Discord voice encryption not ready (protocol v%s, session %s), so the reply wasn't spoken",
                            st["dave_version"], st["session"])
                if notify is not None:
                    try:
                        await notify("-# 🔇 Discord's encrypted voice session isn't ready, so you wouldn't hear me. "
                                     "Text replies still work. Say **leave voice** then **join voice** to retry.")
                    except Exception:  # noqa: BLE001
                        pass
                self._arm_idle()
                return
            path = os.path.join(tempfile.gettempdir(), "uri-voice.mp3")
            try:
                st = await asyncio.to_thread(self.settings)
                try:
                    await synthesize(spoken, path, st)
                except Exception:  # noqa: BLE001 - the free service sometimes drops a request: retry, then the default voice
                    await asyncio.sleep(1.5)
                    try:
                        await synthesize(spoken, path, st)
                    except Exception:  # noqa: BLE001
                        await synthesize(spoken, path, dict(DEFAULTS))
                import discord
                if self.vc.is_playing():
                    self.vc.stop()
                done = asyncio.Event()
                loop = asyncio.get_running_loop()
                source = await discord.FFmpegOpusAudio.from_probe(path)
                counted = _Counted(source)
                self.vc.play(counted, after=lambda e: loop.call_soon_threadsafe(done.set))
                await asyncio.wait_for(done.wait(), timeout=120)
                self.last_packets = counted.n
            except Exception:  # noqa: BLE001
                log.warning("couldn't speak the reply", exc_info=True)
        self._arm_idle()

    def _arm_idle(self) -> None:
        if self._idle:
            self._idle.cancel()

        async def later():
            await asyncio.sleep(IDLE_S)
            await self.leave()
        self._idle = asyncio.create_task(later())

    async def owner_moved(self, before_channel, after_channel) -> None:
        """Follow the owner out: leave when they leave Uri's channel."""
        if self.vc and self.vc.is_connected() and before_channel is not None and before_channel.id == self.vc.channel.id \
                and (after_channel is None or after_channel.id != self.vc.channel.id):
            await self.leave()


import discord  # noqa: E402 - Discord's player only accepts its own AudioSource type


class _Counted(discord.AudioSource):
    """Wraps an audio source to count the packets actually sent (for "voice check")."""

    def __init__(self, source):
        self.source, self.n = source, 0

    def read(self) -> bytes:
        data = self.source.read()
        if data:
            self.n += 1
        return data

    def is_opus(self) -> bool:
        return self.source.is_opus()

    def cleanup(self) -> None:
        self.source.cleanup()
