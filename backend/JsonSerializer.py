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
from loguru import logger

from pipecat.frames.frames import (
    AudioRawFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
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

    def __init__(self, sample_rate: int):
        super().__init__()
        self._sample_rate = sample_rate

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
                if not data:
                    return None
                return InputAudioRawFrame(
                    audio=bytes(data),
                    num_channels=1,
                    sample_rate=self._sample_rate
                )

            message = json.loads(data)
            if message.get("event") == MessageType.MEDIA:
                return InputAudioRawFrame(
                    audio=base64.b64decode(message["data"]),
                    num_channels=1,
                    sample_rate=self._sample_rate
                )

            logger.warning(f'Unhandled message event: {message.get("event")}')
            return None

        except Exception as e:
            logger.error(f"Error deserializing data: {e}, raw data type: {type(data)}")
            return None
