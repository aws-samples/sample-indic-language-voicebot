# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Audio Serializer for WebSocket Communication

This module provides a serializer for audio over WebSocket connections.
Audio is exchanged as binary frames of raw PCM16; control events are JSON text frames.

The serializer is designed to work with the Pipecat audio processing pipeline and handles:
- Serialization of outgoing audio frames to binary PCM
- Deserialization of incoming binary PCM (or legacy base64 JSON) to audio frames
- Special handling for interruption events
"""

import base64
import json
import time
from loguru import logger

from pipecat.frames.frames import (
    AudioRawFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    OutputTransportMessageUrgentFrame,
)
from pipecat.serializers.base_serializer import FrameSerializer


class MessageType:
    """
    Message type constants for WebSocket communication.
    
    Attributes:
        MEDIA (str): Legacy JSON message containing base64-encoded PCM audio
        USER_TRANSCRIPT (str): Message containing transcribed user speech
        BOT_TRANSCRIPT (str): Message containing bot response text
        INTERRUPTION (str): Message signaling an interruption event
    """
    MEDIA = "media"
    USER_TRANSCRIPT = "user_transcript"
    BOT_TRANSCRIPT = "bot_transcript"
    INTERRUPTION = "interruption"

class JsonSerializer(FrameSerializer):
    """
    Audio travels as binary WebSocket frames of raw little-endian PCM16 mono (no base64, ~33%
    smaller). Control events such as interruptions are JSON text frames. Incoming JSON
    `media` messages with base64 audio are still accepted for older clients.
    """

    # PCM16 mono: 2 bytes per sample. Cap one message at 200 ms of 16 kHz audio; the frontend
    # sends 1024-byte (32 ms) chunks, so legitimate clients are far below this.
    BYTES_PER_SAMPLE = 2
    MAX_AUDIO_BYTES = 6400
    # Per-session input budget: refills at 2x realtime (16 kHz * 2 bytes * 2) with a 2 s burst,
    # so a client cannot make the CPU-bound filter/VAD stages run much faster than realtime.
    BUDGET_BYTES_PER_SEC = 64000
    BUDGET_BURST_BYTES = 64000

    def __init__(self, sample_rate: int):
        super().__init__()
        self._sample_rate = sample_rate
        self._budget = self.BUDGET_BURST_BYTES
        self._budget_updated = time.monotonic()

    def _audio_frame(self, audio: bytes) -> InputAudioRawFrame | None:
        """
        Wrap PCM16 bytes in an InputAudioRawFrame, or drop the payload if it is empty,
        oversized, or not a whole number of samples. A misaligned buffer would make the
        downstream resampler raise and stop the transport's audio consumer task.
        """
        if not audio:
            return None
        if len(audio) % self.BYTES_PER_SAMPLE or len(audio) > self.MAX_AUDIO_BYTES:
            logger.warning(f"Dropping invalid PCM16 audio payload of {len(audio)} bytes")
            return None
        now = time.monotonic()
        self._budget = min(self.BUDGET_BURST_BYTES,
                           self._budget + (now - self._budget_updated) * self.BUDGET_BYTES_PER_SEC)
        self._budget_updated = now
        if len(audio) > self._budget:
            return None  # client is sending faster than realtime; drop the excess
        self._budget -= len(audio)
        return InputAudioRawFrame(
            audio=audio,
            num_channels=1,
            sample_rate=self._sample_rate
        )

    async def serialize(self, frame: Frame) -> str | bytes | None:
        """
        Convert a Pipecat frame into a WebSocket payload.

        Returns:
            bytes for audio (sent as a binary frame), a JSON string for interruption events,
            or None for frames that are not sent to the client.
        """
        try:
            if isinstance(frame, AudioRawFrame):
                return bytes(frame.audio)

            elif isinstance(frame, InterruptionFrame):
                return json.dumps({
                    "event": MessageType.INTERRUPTION,
                    "data": None
                })

            elif isinstance(frame, OutputTransportMessageUrgentFrame):
                # Transcript events ({"event": "user_transcript" | "bot_transcript", "data": text})
                return json.dumps(frame.message)

            return None

        except Exception as e:
            logger.error(f"Error serializing frame: {e}")
            return None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        """
        Convert a WebSocket message into a Pipecat frame.

        Binary messages are raw PCM16 mono audio at the configured sample rate. Text messages
        are JSON; `{"event": "media", "data": "<base64 PCM16>"}` is accepted for compatibility.
        """
        try:
            if isinstance(data, (bytes, bytearray)):
                return self._audio_frame(bytes(data))

            message = json.loads(data)
            if message.get("event") == MessageType.MEDIA:
                encoded = message.get("data") or ""
                if len(encoded) > (self.MAX_AUDIO_BYTES * 4) // 3 + 4:
                    logger.warning(f"Dropping oversized base64 audio payload of {len(encoded)} chars")
                    return None
                return self._audio_frame(base64.b64decode(encoded))

            logger.warning(f'Unhandled message event: {message.get("event")}')
            return None

        except Exception as e:
            logger.error(f"Error deserializing data: {e}, raw data type: {type(data)}")
            return None
