# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import os
import sys
import asyncio
import time
from loguru import logger
from dotenv import load_dotenv
import boto3
import uvicorn
from fastapi import FastAPI, WebSocket
from starlette.websockets import WebSocketState
from fastapi.middleware.cors import CORSMiddleware
from pipecat.audio.vad.silero import SileroVADAnalyzer, VADParams
from pipecat.audio.filters.rnnoise_filter import RNNoiseFilter
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMRunFrame,
    LLMTextFrame,
    OutputTransportMessageUrgentFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSTextFrame,
    TTSUpdateSettingsFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.workers.runner import WorkerRunner
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.turns.user_start.transcription_user_turn_start_strategy import TranscriptionUserTurnStartStrategy
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.transcriptions.language import Language
from pipecat.services.aws.tts import AWSPollyTTSService
from pipecat.services.aws.stt import AWSTranscribeSTTService
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.strands_agents import StrandsAgentsProcessor
from pipecat.services.llm_service import FunctionCallParams
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.adapters.llm.schemas.direct_function import tool_options
from strands import Agent, tool
from strands.models import BedrockModel
from strands.hooks import BeforeToolCallEvent
from pipecat.services.aws.nova_sonic.llm import AWSNovaSonicLLMService, AudioConfig
from pipecat.services.smallest.stt import SmallestSTTService
from pipecat.services.smallest.tts import SmallestTTSService, language_to_smallest_tts_language
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.observers.loggers.llm_log_observer import LLMLogObserver
from functools import wraps
import inspect

from JsonSerializer import JsonSerializer, MessageType
from utils import (
    AUTH_SUBPROTOCOL,
    get_token_from_subprotocols,
    update_credentials,
    verify_cognito_id_token,
)
from usecase import build_system_prompt, get_tools

load_dotenv(override=True)
# Explicit log level instead of loguru's DEBUG default. Conversation content (pipecat service
# transcripts, LLMLogObserver) is only logged at DEBUG, so it is off unless LOG_LEVEL=DEBUG.
logger.remove()
logger.add(sys.stderr, level=os.getenv("LOG_LEVEL", "INFO"))
USER_POOL_ID =  os.environ["USER_POOL_ID"]
APP_CLIENT_ID =  os.environ["APP_CLIENT_ID"]
REGION = os.environ["AWS_DEFAULT_REGION"]
# Model for the STT -> LLM -> TTS pipelines. If LLM_MODEL_PARAM names an SSM parameter, the model
# ID is read from it at the start of each session (cached briefly), so it can be changed without a
# redeploy; LLM_MODEL is the fallback.
LLM_MODEL = os.getenv("LLM_MODEL")
LLM_MODEL_PARAM = os.getenv("LLM_MODEL_PARAM")
LLM_MODEL_CACHE_SECS = 60
# "off" (default): turn off model thinking where the model allows it, for faster first replies.
# "default": leave the model's own thinking behaviour.
LLM_THINKING = os.getenv("LLM_THINKING", "off")

# Nova 2.5 Sonic is available in us-east-1, us-west-2, eu-north-1 and ap-northeast-1.
NOVA_SONIC_MODEL = os.getenv("NOVA_SONIC_MODEL", "amazon.nova-2-5-sonic")
NOVA_SONIC_REGION = os.getenv("NOVA_SONIC_REGION", "us-east-1")

# Pinned so the voice IDs below stay valid if pipecat changes its default model.
SMALLEST_TTS_MODEL = "lightning_v3.1_pro"
SMALLEST_MALE_VOICES = {'rajib', 'aviraj', 'vyom', 'zoravar', 'reyansh', 'ahan'}

SAMPLE_RATE = 16000

# Session limits, so an abandoned tab doesn't keep STT/TTS/LLM streams (and billing) running.
# Idle = no user or bot speech/transcription for this long.
IDLE_TIMEOUT_SECS = int(os.getenv("IDLE_TIMEOUT_SECS", "180"))
MAX_SESSION_SECS = int(os.getenv("MAX_SESSION_SECS", "900"))

PIPELINES = ("transcribe-polly", "smallest", "novasonic")

# WebSocket close codes (application range 4000-4999) surfaced to the frontend.
WS_CLOSE_BAD_REQUEST = 4400
WS_CLOSE_UNAVAILABLE = 4503
WS_CLOSE_SESSION_TIMEOUT = 4408

LANGUAGE_GREETINGS = {
    'english': "Hello! How can I help you today?",
    'hindi': "नमस्ते! मैं आज आपकी कैसे मदद कर सकती हूँ?",
    'bengali': "নমস্কার! আমি আজ আপনাকে কীভাবে সাহায্য করতে পারি?",
    'gujarati': "નમસ્તે! હું આજે તમારી કેવી રીતે મદદ કરી શકું?",
    'kannada': "ನಮಸ್ಕಾರ! ನಾನು ಇಂದು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಬಹುದು?",
    'malayalam': "നമസ്കാരം! ഇന്ന് ഞാൻ നിങ്ങളെ എങ്ങനെ സഹായിക്കാം?",
    'marathi': "नमस्कार! मी आज तुम्हाला कशी मदत करू शकते?",
    'tamil': "வணக்கம்! இன்று நான் உங்களுக்கு எப்படி உதவ முடியும்?",
    'telugu': "నమస్కారం! ఈ రోజు నేను మీకు ఎలా సహాయం చేయగలను?",
    'odia': "ନମସ୍କାର! ଆଜି ମୁଁ ଆପଣଙ୍କୁ କିପରି ସାହାଯ୍ୟ କରିପାରିବି?",
    'punjabi': "ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਅੱਜ ਮੈਂ ਤੁਹਾਡੀ ਕਿਵੇਂ ਮਦਦ ਕਰ ਸਕਦੀ ਹਾਂ?",
    'assamese': "নমস্কাৰ! আজি মই আপোনাক কেনেকৈ সহায় কৰিব পাৰোঁ?",
}

# Nova Sonic voices per language. The first entry is the default.
# See https://docs.aws.amazon.com/nova/latest/nova2-userguide/sonic-language-support.html
NOVA_SONIC_VOICES = {
    'english': ['kiara', 'arjun', 'tiffany', 'matthew', 'amy', 'olivia'],
    'hindi': ['kiara', 'arjun', 'tiffany', 'matthew'],
    # Multilingual (English + Hindi): the Indian voices speak both; tiffany/matthew are polyglot.
    'multi': ['kiara', 'arjun', 'tiffany', 'matthew'],
}

# Multilingual modes. Smallest.ai STT detects the language of each utterance within a regional
# group; the bot replies in that language and switches the TTS voice to match. Nova Sonic
# handles speech natively, so its multilingual mode just lets the model follow the user.
# See https://docs.smallest.ai/models/speech-to-text/features/language-detection
SMALLEST_MULTILINGUAL = {
    'multi-north': {
        'stt_language': 'north_indic',
        'languages': ('english', 'hindi', 'gujarati', 'marathi', 'bengali', 'odia'),
        'start': 'hindi',
    },
    'multi-south': {
        'stt_language': 'multi-south-indic',  # Beta on Smallest's side
        'languages': ('english', 'tamil', 'telugu', 'kannada', 'malayalam'),
        'start': 'english',
    },
}
NOVA_SONIC_MULTILINGUAL = 'multi'

NOVA_SONIC_MALE_VOICES = {'arjun', 'matthew'}

secrets_client = boto3.client(service_name='secretsmanager',region_name=os.getenv('AWS_DEFAULT_REGION'))
ssm_client = boto3.client(service_name='ssm', region_name=os.getenv('AWS_DEFAULT_REGION'))
_llm_model_cache: tuple[str | None, float] = (None, 0.0)


def get_llm_model_id() -> str:
    """
    Returns the LLM model / inference profile ID: from the SSM parameter when configured (cached for
    LLM_MODEL_CACHE_SECS), else LLM_MODEL. Blocking; call via asyncio.to_thread from async code.
    """
    global _llm_model_cache
    cached, fetched_at = _llm_model_cache
    if cached and time.monotonic() - fetched_at < LLM_MODEL_CACHE_SECS:
        return cached

    if LLM_MODEL_PARAM:
        try:
            model_id = ssm_client.get_parameter(Name=LLM_MODEL_PARAM)['Parameter']['Value'].strip()
            if model_id:
                _llm_model_cache = (model_id, time.monotonic())
                return model_id
        except Exception as e:
            logger.warning(f"Could not read LLM model from SSM parameter {LLM_MODEL_PARAM}; using LLM_MODEL: {e}")

    if not LLM_MODEL:
        raise RuntimeError("No LLM model configured: set LLM_MODEL or LLM_MODEL_PARAM")
    return LLM_MODEL


def thinking_request_fields(model_id: str) -> dict | None:
    """
    Extra Bedrock request fields that turn thinking off (LLM_THINKING=off) for models that think by
    default, so the first spoken words aren't delayed. Non-Claude models need nothing.
    """
    if LLM_THINKING != "off":
        return None
    model = model_id.lower()
    if "anthropic.claude" not in model:
        return None
    if any(name in model for name in ("opus-5-5", "fable", "mythos")):
        logger.warning(f"Thinking can't be turned off for {model_id}; using the model's default")
        return None
    if "sonnet-5-5" in model:
        # Claude Sonnet 5.5 rejects "disabled"; "between_tools" is its thinking-off mode.
        return {"thinking": {"type": "between_tools"}}
    return {"thinking": {"type": "disabled"}}
_smallest_api_key = None


class PipelineUnavailableError(Exception):
    """Raised when the requested pipeline cannot be started (e.g. missing third-party API key)."""


def get_smallest_api_key() -> str | None:
    """
    Lazily loads the Smallest.ai API key from Secrets Manager. Returns None when it is not
    configured, so the rest of the app keeps working without it. Only a successful lookup
    is cached, so a secret added later is picked up without a restart.
    """
    global _smallest_api_key
    if _smallest_api_key:
        return _smallest_api_key

    secret_id = os.getenv("SMALLEST_API_KEY")
    if not secret_id:
        logger.warning("SMALLEST_API_KEY is not set; the Smallest.ai pipeline is disabled.")
        return None

    try:
        _smallest_api_key = secrets_client.get_secret_value(SecretId=secret_id)['SecretString']
    except Exception as e:
        logger.warning(f"Could not load the Smallest.ai API key from Secrets Manager; the Smallest.ai pipeline is disabled: {e}")
        return None

    return _smallest_api_key

LANGUAGE_ENUMS = {
    'english': Language.EN,
    'hindi': Language.HI,
    'bengali': Language.BN,
    'gujarati': Language.GU,
    'kannada': Language.KN,
    'malayalam': Language.ML,
    'marathi': Language.MR,
    'tamil': Language.TA,
    'telugu': Language.TE,
    'odia': Language.OR,
    'punjabi': Language.PA,
    'assamese': Language.AS
}
# Language code reported by the STT (e.g. "mr" or "mr-IN") -> UI language name.
LANGUAGE_BY_CODE = {str(code): name for name, code in LANGUAGE_ENUMS.items()}

def map_language_string_to_enum(language: str) -> Language:
    mapped_language = LANGUAGE_ENUMS.get(language, Language.EN)

    logger.info(f"Mapped language '{language}' to {mapped_language}")
    return mapped_language

def get_voice_id_for_service(service_name: str, language: Language) -> str:
    VOICE_MAPS = {
        'transcribe-polly': {
            Language.EN: 'Danielle',  # English (US) - Neural voice
            Language.HI: 'Kajal',     # Hindi (India) - Neural voice
        },
        # Smallest.ai lightning_v3.1_pro voices (see SMALLEST_TTS_MODEL), one per language.
        # Male voices must also be listed in SMALLEST_MALE_VOICES so the prompt matches.
        'smallest': {
            Language.EN: 'meher',     # female
            Language.HI: 'meher',     # female
            Language.MR: 'mrunal',    # female
            Language.TA: 'malar',     # female
            Language.ML: 'parvathy',  # female
            Language.TE: 'sravani',   # female
            Language.KN: 'spoorthi',  # female
            Language.PA: 'jasleen',   # female
            Language.BN: 'rajib',     # male
            Language.OR: 'sasmita',   # female
            Language.GU: 'krupa',     # female
        },
    }

    service_voice_map = VOICE_MAPS.get(service_name.lower(), {})
    voice_id = service_voice_map.get(language, service_voice_map.get(Language.EN))

    logger.info(f"Selected voice '{voice_id}' for service '{service_name}' with language '{language}'")
    return voice_id

def resolve_nova_sonic_voice(language: str, voice: str | None) -> str:
    """Returns the requested Nova Sonic voice if it is valid for the language, else the language default."""
    voices = NOVA_SONIC_VOICES.get(language, NOVA_SONIC_VOICES['english'])
    if voice in voices:
        return voice
    if voice:
        logger.warning(f"Voice '{voice}' is not supported for '{language}' on Nova Sonic; using '{voices[0]}'")
    return voices[0]

def create_strands_tools(tools) -> list:
    strands_tools = []

    for curr_tool in tools:
        @tool
        @wraps(curr_tool)
        async def strands_wrapper(*args, _method=curr_tool, **kwargs):
            return await _method(*args, **kwargs)

        strands_wrapper.__name__ = curr_tool.__name__
        strands_wrapper.__doc__ = curr_tool.__doc__
        strands_wrapper.__annotations__ = {
            k: v for k, v in curr_tool.__annotations__.items()
            if k != 'return'
        }

        strands_tools.append(strands_wrapper)

    return strands_tools


def create_pipecat_tools(tools) -> list:
    pipecat_tools = []

    for tool in tools:
        sig = inspect.signature(tool)
        param_names = [p.name for p in sig.parameters.values()]
        param_str = ', '.join(param_names)

        wrapper_code = f'''
async def {tool.__name__}(params: FunctionCallParams, {param_str}):
    """{tool.__doc__ or ''}"""
    result = await _method({param_str})
    await params.result_callback(result)
'''
        local_ns = {'FunctionCallParams': FunctionCallParams, '_method': tool}
        exec(wrapper_code, local_ns)
        pipecat_wrapper = local_ns[tool.__name__]

        original_annotations = {
            k: v for k, v in tool.__annotations__.items()
            if k != 'return'
        }
        pipecat_wrapper.__annotations__ = {
            'params': FunctionCallParams,
            **original_annotations
        }
        # Tool calls keep running if the user interrupts, so their results still reach the model.
        pipecat_wrapper = tool_options(pipecat_wrapper, cancel_on_interruption=False)

        pipecat_tools.append(pipecat_wrapper)

    return pipecat_tools

class ThinkingTagFilter(FrameProcessor):
    """
    Streams LLM text straight through to TTS while dropping <thinking>...</thinking> blocks.

    Tags can be split across streamed chunks, so a possible partial tag at the end of a chunk
    is held back until the next chunk arrives. A missing closing tag drops everything after
    <thinking>; a stray closing tag is removed.
    """
    OPEN_TAG = "<thinking>"
    CLOSE_TAG = "</thinking>"

    def __init__(self):
        super().__init__()
        self._reset()

    def _reset(self):
        self._buffer = ""
        self._in_thinking = False

    @staticmethod
    def _partial_tag_suffix_len(text: str, tags) -> int:
        """Length of the longest suffix of text that is a proper prefix of any tag."""
        longest = 0
        for tag in tags:
            for size in range(min(len(tag) - 1, len(text)), 0, -1):
                if text.endswith(tag[:size]):
                    longest = max(longest, size)
                    break
        return longest

    def _filter(self, text: str) -> str:
        self._buffer += text
        output = []

        while self._buffer:
            lower = self._buffer.lower()
            if self._in_thinking:
                end = lower.find(self.CLOSE_TAG)
                if end == -1:
                    keep = self._partial_tag_suffix_len(lower, [self.CLOSE_TAG])
                    self._buffer = self._buffer[len(self._buffer) - keep:] if keep else ""
                    break
                self._buffer = self._buffer[end + len(self.CLOSE_TAG):]
                self._in_thinking = False
                continue

            open_idx = lower.find(self.OPEN_TAG)
            close_idx = lower.find(self.CLOSE_TAG)
            matches = [(i, tag) for i, tag in ((open_idx, self.OPEN_TAG), (close_idx, self.CLOSE_TAG)) if i != -1]
            if matches:
                idx, tag = min(matches)
                output.append(self._buffer[:idx])
                self._buffer = self._buffer[idx + len(tag):]
                self._in_thinking = tag == self.OPEN_TAG
                continue

            keep = self._partial_tag_suffix_len(lower, [self.OPEN_TAG, self.CLOSE_TAG])
            output.append(self._buffer[:len(self._buffer) - keep])
            self._buffer = self._buffer[len(self._buffer) - keep:] if keep else ""
            break

        return "".join(output)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, (LLMFullResponseStartFrame, InterruptionFrame)):
            self._reset()

        elif isinstance(frame, LLMTextFrame):
            text = self._filter(frame.text)
            if text:
                await self.push_frame(LLMTextFrame(text=text), direction)
            return

        elif isinstance(frame, LLMFullResponseEndFrame):
            # Whatever is left is plain text that only looked like the start of a tag.
            if self._buffer and not self._in_thinking:
                await self.push_frame(LLMTextFrame(text=self._buffer), direction)
            self._reset()

        await self.push_frame(frame, direction)


async def create_stt_tts_services(pipeline, language, stt_language: str | None = None):
    """
    Creates the STT and TTS services. `language` sets the TTS language/voice; `stt_language`
    optionally overrides the STT language, e.g. a Smallest regional group for auto-detection.
    """
    language = map_language_string_to_enum(language)
    voice_id = get_voice_id_for_service(pipeline, language)

    if pipeline.lower() == "transcribe-polly":
        # Credentials come from the environment / default AWS credential chain (ECS task role).
        stt = AWSTranscribeSTTService(
            region=REGION,
            sample_rate=SAMPLE_RATE,
            settings=AWSTranscribeSTTService.Settings(language=language),
        )
        tts = AWSPollyTTSService(
            region=REGION,
            sample_rate=SAMPLE_RATE,
            settings=AWSPollyTTSService.Settings(
                voice=voice_id,
                language=language,
                engine="neural",
            ),
        )

    elif pipeline.lower() == "smallest":
        api_key = get_smallest_api_key()
        if not api_key:
            raise PipelineUnavailableError("Smallest.ai is not configured on the server. Choose another pipeline.")

        if not language_to_smallest_tts_language(language):
            logger.warning(f"Language {language} not supported by Smallest, defaulting to English")
            language = Language.EN

        stt = SmallestSTTService(
            api_key=api_key,
            sample_rate=SAMPLE_RATE,
            settings=SmallestSTTService.Settings(
                # A regional group string (e.g. "north_indic") is passed to Smallest as-is.
                language=stt_language or language,
                numerals="auto",
            ),
        )
        tts = SmallestTTSService(
            api_key=api_key,
            sample_rate=SAMPLE_RATE,
            settings=SmallestTTSService.Settings(
                model=SMALLEST_TTS_MODEL,
                language=language,
                voice=voice_id,
                speed=0.9,
            ),
        )

    else:
        raise ValueError(f"Unsupported pipeline vendor: {pipeline}")

    return (stt, tts)

def voice_gender(voice: str) -> str:
    return "male" if voice in SMALLEST_MALE_VOICES or voice in NOVA_SONIC_MALE_VOICES else "female"


class LanguageSwitcher(FrameProcessor):
    """
    Multilingual mode for STT -> LLM -> TTS pipelines. Watches the language the STT detects on
    each final transcript and, when it changes, points the agent's prompt at that language and
    switches the TTS voice/language, before the reply is generated.
    """

    def __init__(self, agent, pipeline: str, languages, start_language: str):
        super().__init__()
        self._agent = agent
        self._pipeline = pipeline
        self._languages = set(languages)
        self._current = start_language

    @staticmethod
    def _detected_language(frame: TranscriptionFrame) -> str | None:
        if not frame.language:
            return None
        code = str(frame.language).split("-")[0].lower()
        return LANGUAGE_BY_CODE.get(code)

    async def _switch_to(self, language: str):
        language_enum = LANGUAGE_ENUMS[language]
        voice = get_voice_id_for_service(self._pipeline, language_enum)
        prompt = build_system_prompt(voice_gender(voice), language, follow_user=True)
        # Strands keeps the prompt as both a string and content blocks; update both.
        self._agent.system_prompt, self._agent._system_prompt_content = self._agent._initialize_system_prompt(prompt)
        await self.push_frame(TTSUpdateSettingsFrame(
            delta=SmallestTTSService.Settings(language=language_enum, voice=voice)
        ))
        logger.info(f"Language switched from '{self._current}' to '{language}' (voice '{voice}')")
        self._current = language

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, TranscriptionFrame):
            detected = self._detected_language(frame)
            if detected in self._languages and detected != self._current:
                await self._switch_to(detected)
            elif frame.language and detected not in self._languages:
                logger.debug(f"Ignoring detected language {frame.language!r}; staying in '{self._current}'")

        await self.push_frame(frame, direction)


class ToolCallInterceptor(FrameProcessor):
    """Speaks the tool's `waiting_message` argument while a long-running tool executes."""

    def __init__(self, agent):
        super().__init__()
        self.agent = agent
        agent.hooks.add_callback(BeforeToolCallEvent, self.my_callback)

    def my_callback(self, event: BeforeToolCallEvent) -> None:
        tool_input = event.tool_use.get("input", {})
        waiting_message = tool_input.get("waiting_message")

        if waiting_message:
            asyncio.create_task(self.send_message(waiting_message))
        else:
            logger.debug(f"No waiting_message for tool '{event.tool_use.get('name')}'")

    async def send_message(self, message: str):
        # TTSSpeakFrame is spoken as its own utterance immediately, even in the middle of
        # a streamed LLM response.
        await self.push_frame(TTSSpeakFrame(message))

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

class TranscriptForwarder(BaseObserver):
    """Sends the user's final transcripts and the bot's spoken text to this session's client."""

    def __init__(self, transport):
        super().__init__()
        self._transport = transport
        self._seen = set()  # an observer sees a frame once per hop; forward it only once

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        if isinstance(frame, TranscriptionFrame):
            event = MessageType.USER_TRANSCRIPT
        elif isinstance(frame, TTSTextFrame):
            # Send bot text only when the output transport passes it on, after the audio queued
            # before it. Text still queued at an interruption is discarded and never sent.
            if data.source is not self._transport.output():
                return
            event = MessageType.BOT_TRANSCRIPT
        else:
            return
        if frame.id in self._seen or not frame.text.strip():
            return
        self._seen.add(frame.id)
        await self._transport.output().send_message(
            OutputTransportMessageUrgentFrame(message={"event": event, "data": frame.text})
        )

async def run_bot(websocket_client, pipeline, language, voice=None):
    update_credentials()

    multilingual = SMALLEST_MULTILINGUAL.get(language) if pipeline == 'smallest' else None
    # Language the bot starts in (and greets in); in multilingual mode it then follows the user.
    reply_language = multilingual['start'] if multilingual else language

    # Created first so a missing API key is reported before any transport is set up.
    if pipeline != 'novasonic':
        stt, tts = await create_stt_tts_services(
            pipeline, reply_language,
            stt_language=multilingual['stt_language'] if multilingual else None,
        )

    transport = FastAPIWebsocketTransport(
        websocket=websocket_client,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_in_sample_rate=SAMPLE_RATE,
            audio_out_enabled=True,
            audio_out_sample_rate=SAMPLE_RATE,
            add_wav_header=False,
            serializer=JsonSerializer(SAMPLE_RATE),
            # Open-source RNNoise suppression on incoming audio, before VAD/STT/Nova Sonic.
            audio_in_filter=RNNoiseFilter(),
            session_timeout=MAX_SESSION_SECS,
        ),
    )

    # min_volume raised from 0.65 so quieter background noise isn't treated as speech;
    # noise restarting the VAD otherwise delays the end of the user's turn.
    vad = VADProcessor(vad_analyzer=SileroVADAnalyzer(params=VADParams(
        min_volume=0.75
    )))

    if pipeline == 'novasonic':
        nova_voice = resolve_nova_sonic_voice(language, voice)
        # Multilingual: no fixed language, so the model follows whatever the user speaks.
        system_prompt = build_system_prompt(
            voice_gender(nova_voice),
            None if language == NOVA_SONIC_MULTILINGUAL else language,
        )
        logger.info(f"Nova Sonic model '{NOVA_SONIC_MODEL}' in {NOVA_SONIC_REGION} with voice '{nova_voice}'")

        llm = AWSNovaSonicLLMService(
            secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
            access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
            session_token=os.getenv("AWS_SESSION_TOKEN"),
            region=NOVA_SONIC_REGION,
            settings=AWSNovaSonicLLMService.Settings(
                model=NOVA_SONIC_MODEL,
                voice=nova_voice,
                system_instruction=system_prompt,
                endpointing_sensitivity="MEDIUM",
            ),
            audio_config=AudioConfig(
                input_sample_rate=SAMPLE_RATE,
                output_sample_rate=SAMPLE_RATE,
            ),
        )

        # Direct functions advertised in the context are registered with the LLM automatically.
        tools = create_pipecat_tools(get_tools())

        context = LLMContext(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "Hello !"},
            ],
            tools= ToolsSchema(standard_tools=tools)
        )
        context_aggregator = LLMContextAggregatorPair(
            context,
            user_params=LLMUserAggregatorParams(
                user_turn_strategies=UserTurnStrategies(
                    start=[TranscriptionUserTurnStartStrategy(
                        enable_interruptions=True,
                        enable_user_speaking_frames=False,
                    )],
                )
            ),
        )

        task_pipeline = Pipeline(
            [
                transport.input(),
                context_aggregator.user(),
                llm,
                transport.output(),
                context_aggregator.assistant(),
            ]
        )

    else:
        llm_model_id = await asyncio.to_thread(get_llm_model_id)
        logger.info(f"LLM model '{llm_model_id}' (thinking: {LLM_THINKING})")
        voice_id = get_voice_id_for_service(pipeline, map_language_string_to_enum(reply_language))
        agent = Agent(
            system_prompt=build_system_prompt(voice_gender(voice_id), reply_language, follow_user=bool(multilingual)),
            model=BedrockModel(
                model_id=llm_model_id,
                region_name=REGION,
                additional_request_fields=thinking_request_fields(llm_model_id),
            ),
            tools=create_strands_tools(get_tools())
        )

        context = LLMContext(
            messages=[
                {"role": "user", "content": "Hello !"}
            ]
        )
        context_aggregator = LLMContextAggregatorPair(context)

        task_pipeline = Pipeline(
            [
                transport.input(),
                vad,
                stt,
                *([LanguageSwitcher(agent, pipeline, multilingual['languages'], reply_language)] if multilingual else []),
                context_aggregator.user(),
                StrandsAgentsProcessor(agent),
                ThinkingTagFilter(),
                ToolCallInterceptor(agent),
                tts,
                transport.output(),
                context_aggregator.assistant(),
            ]
        )

    task = PipelineWorker(
        task_pipeline,
        params=PipelineParams(
            enable_metrics=True,
            enable_usage_metrics=True,
            audio_in_sample_rate=SAMPLE_RATE,
            audio_out_sample_rate=SAMPLE_RATE,
        ),
        observers=[TranscriptForwarder(transport)]
        + ([LLMLogObserver()] if os.getenv("LLM_DEBUG_LOGGING") == "1" else []),
        idle_timeout_secs=IDLE_TIMEOUT_SECS,
        # Closed by on_idle_timeout below, so the client is told why.
        cancel_on_idle_timeout=False,
    )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        logger.info(f"Client connected to '{pipeline}' pipeline")
        greeting = LANGUAGE_GREETINGS.get(reply_language, LANGUAGE_GREETINGS['english'])
        await task.queue_frames([LLMRunFrame() if pipeline == 'novasonic' else TTSSpeakFrame(greeting)])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Pipecat Client disconnected")
        await task.cancel()

    @transport.event_handler("on_session_timeout")
    async def on_session_timeout(transport, client):
        logger.info(f"Session reached the {MAX_SESSION_SECS}s limit; closing")
        await close_websocket(websocket_client, WS_CLOSE_SESSION_TIMEOUT, "Session time limit reached. Engage again to continue.")
        await task.cancel()

    @task.event_handler("on_idle_timeout")
    async def on_idle_timeout(task):
        logger.info(f"Session idle for {IDLE_TIMEOUT_SECS}s; closing")
        await close_websocket(websocket_client, WS_CLOSE_SESSION_TIMEOUT, "Session ended due to inactivity.")
        await task.cancel()

    @task.event_handler("on_pipeline_error")
    async def on_pipeline_error(task, frame):
        logger.error(f"Pipeline error: {frame}")

    runner = WorkerRunner(handle_sigint=False, force_gc=True)
    await runner.run(task)
    logger.info("After RUN TASK: Pipeline completed")

async def close_websocket(websocket: WebSocket, code: int, reason: str):
    """Closes the WebSocket with an application close code/reason if it is still open."""
    if websocket.application_state != WebSocketState.CONNECTED or websocket.client_state != WebSocketState.CONNECTED:
        return
    try:
        await websocket.close(code=code, reason=reason)
    except Exception as e:
        logger.debug(f"WebSocket already closed: {e}")

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
async def health():
    return {"message": "OK\n"}

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    # The ID token arrives as an `auth.<token>` subprotocol (Sec-WebSocket-Protocol header),
    # never in the URL, so it stays out of access logs.
    subprotocols = websocket.scope.get("subprotocols") or []
    token = get_token_from_subprotocols(subprotocols)

    claims = await asyncio.to_thread(verify_cognito_id_token, token) if token else None
    if not claims:
        logger.warning("WebSocket authentication failed")
        await websocket.close(code=403)
        return
    logger.info(f"WebSocket authenticated for user sub={claims['sub']}")

    # Echo only the plain subprotocol; the token-bearing one is never sent back.
    await websocket.accept(subprotocol=AUTH_SUBPROTOCOL if AUTH_SUBPROTOCOL in subprotocols else None)
    logger.info(f"WebSocket connection accepted")

    pipeline = websocket.query_params.get("pipeline")
    language = websocket.query_params.get("language") or "english"
    voice = websocket.query_params.get("voice")

    language_supported = (
        language in LANGUAGE_GREETINGS
        or (pipeline == 'smallest' and language in SMALLEST_MULTILINGUAL)
        or (pipeline == 'novasonic' and language == NOVA_SONIC_MULTILINGUAL)
    )
    if pipeline not in PIPELINES or not language_supported:
        logger.error(f"Rejected connection with pipeline={pipeline!r} language={language!r}")
        await websocket.close(code=WS_CLOSE_BAD_REQUEST, reason="Unsupported pipeline or language.")
        return

    try:
        await run_bot(websocket, pipeline, language, voice)
    except PipelineUnavailableError as e:
        logger.warning(f"Pipeline '{pipeline}' unavailable: {e}")
        await websocket.close(code=WS_CLOSE_UNAVAILABLE, reason=str(e))
    except Exception as e:
        logger.exception(f"CRITICAL: Exception in run_bot: {e}", exc_info=True)
        try:
            await websocket.close(code=1011, reason="Internal server error")
        except Exception as close_error:
            logger.exception(f"Error closing websocket: {close_error}")
    finally:
        logger.info(f"WebSocket connection closed.")

async def main():
    logger.info("App starting")
    # Bound inbound WebSocket messages: no compression (so a tiny frame cannot inflate into a
    # huge buffer), 64 KB max message, and a short per-connection receive queue.
    config = uvicorn.Config(app, host="0.0.0.0", port=8080,
                            ws_max_size=65536, ws_max_queue=8, ws_per_message_deflate=False)
    server = uvicorn.Server(config)
    await server.serve()

if __name__ == "__main__":
    asyncio.run(main())
