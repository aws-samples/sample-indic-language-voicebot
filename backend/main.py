# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import os
import asyncio
from loguru import logger
from dotenv import load_dotenv
import boto3
import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from pipecat.audio.vad.silero import SileroVADAnalyzer, VADParams
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMRunFrame,
    LLMTextFrame,
    TTSSpeakFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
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
from strands import Agent, tool
from strands.hooks import BeforeToolCallEvent
from pipecat.services.aws.nova_sonic.llm import AWSNovaSonicLLMService, AudioConfig
from pipecat.services.smallest.stt import SmallestSTTService
from pipecat.services.smallest.tts import SmallestTTSService, language_to_smallest_tts_language
from pipecat.observers.loggers.llm_log_observer import LLMLogObserver
from functools import wraps
import inspect

from JsonSerializer import JsonSerializer
from utils import validate_websocket_auth, update_credentials
from usecase import build_system_prompt, get_tools

load_dotenv(override=True)
USER_POOL_ID =  os.environ["USER_POOL_ID"]
APP_CLIENT_ID =  os.environ["APP_CLIENT_ID"]
REGION = os.environ["AWS_DEFAULT_REGION"]
LLM_MODEL = os.environ["LLM_MODEL"]

# Nova 2.5 Sonic is available in us-east-1, us-west-2, eu-north-1 and ap-northeast-1.
NOVA_SONIC_MODEL = os.getenv("NOVA_SONIC_MODEL", "amazon.nova-2-5-sonic")
NOVA_SONIC_REGION = os.getenv("NOVA_SONIC_REGION", "us-east-1")

SAMPLE_RATE = 16000

PIPELINES = ("transcribe-polly", "smallest", "novasonic")

# WebSocket close codes (application range 4000-4999) surfaced to the frontend.
WS_CLOSE_BAD_REQUEST = 4400
WS_CLOSE_UNAVAILABLE = 4503

LANGUAGE_GREETINGS = {
    'english': "Hello! How can I help you today?",
    'hindi': "नमस्ते! मैं आज आपकी कैसे मदद कर सकती हूँ?",
    'bengali': "নমস্কার! আমি আজ আপনাকে কীভাবে সাহায্য করতে পারি?",
    'gujarati': "નમસ્તે! હું આજે તમારી કેવી રીતે મદદ કરી શકું?",
    'kannada': "ನಮಸ್ಕಾರ! ನಾನು ಇಂದು ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಬಹುದು?",
    'malayalam': "നമസ്കാരം! ഇന്ന് ഞാൻ നിങ്ങളെ എങ്ങനെ സഹായിക്കാം?",
    'marathi': "नमस्कार! मी आज तुम्हाला कशी मदत करू शकतो?",
    'tamil': "வணக்கம்! இன்று நான் உங்களுக்கு எப்படி உதவ முடியும்?",
    'telugu': "నమస్కారం! ఈ రోజు నేను మీకు ఎలా సహాయం చేయగలను?",
    'odia': "ନମସ୍କାର! ଆଜି ମୁଁ ଆପଣଙ୍କୁ କିପରି ସାହାଯ୍ୟ କରିପାରିବି?",
    'punjabi': "ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਅੱਜ ਮੈਂ ਤੁਹਾਡੀ ਕਿਵੇਂ ਮਦਦ ਕਰ ਸਕਦਾ ਹਾਂ?",
    'assamese': "নমস্কাৰ! আজি মই আপোনাক কেনেকৈ সহায় কৰিব পাৰোঁ?",
}

# Nova Sonic voices per language. The first entry is the default.
# See https://docs.aws.amazon.com/nova/latest/nova2-userguide/sonic-language-support.html
NOVA_SONIC_VOICES = {
    'english': ['kiara', 'arjun', 'tiffany', 'matthew', 'amy', 'olivia'],
    'hindi': ['kiara', 'arjun', 'tiffany', 'matthew'],
}
NOVA_SONIC_MALE_VOICES = {'arjun', 'matthew'}

secrets_client = boto3.client(service_name='secretsmanager',region_name=os.getenv('AWS_DEFAULT_REGION'))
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

def map_language_string_to_enum(language: str) -> Language:
    language_map = {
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

    mapped_language = language_map.get(language, Language.EN)

    logger.info(f"Mapped language '{language}' to {mapped_language}")
    return mapped_language

def get_voice_id_for_service(service_name: str, language: Language) -> str:
    VOICE_MAPS = {
        'transcribe-polly': {
            Language.EN: 'Danielle',  # English (US) - Neural voice
            Language.HI: 'Kajal',     # Hindi (India) - Neural voice
        },
        'smallest': {
            Language.EN: 'aisha',     # English
            Language.HI: 'aisha',     # Hindi
            Language.BN: 'arnab',     # Bengali - fallback to Hindi
            Language.GU: 'gargi',     # Gujarati - fallback to Hindi
            Language.KN: 'ashwin',     # Kannada - fallback to Hindi
            Language.MR: 'karan',     # Marathi - fallback to Hindi
            Language.TA: 'nithya',     # Tamil - fallback to Hindi,
            Language.ML: 'harish'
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


async def create_stt_tts_services(pipeline, language):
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
                language=language,
                numerals="auto",
            ),
        )
        tts = SmallestTTSService(
            api_key=api_key,
            sample_rate=SAMPLE_RATE,
            settings=SmallestTTSService.Settings(
                language=language,
                voice=voice_id,
                speed=0.9,
            ),
        )

    else:
        raise ValueError(f"Unsupported pipeline vendor: {pipeline}")

    return (stt, tts)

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

async def run_bot(websocket_client, pipeline, language, voice=None):
    update_credentials()

    # Created first so a missing API key is reported before any transport is set up.
    if pipeline != 'novasonic':
        stt, tts = await create_stt_tts_services(pipeline, language)

    transport = FastAPIWebsocketTransport(
        websocket=websocket_client,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_in_sample_rate=SAMPLE_RATE,
            audio_out_enabled=True,
            audio_out_sample_rate=SAMPLE_RATE,
            add_wav_header=False,
            serializer=JsonSerializer(SAMPLE_RATE),
        ),
    )

    vad = VADProcessor(vad_analyzer=SileroVADAnalyzer(params=VADParams(
        min_volume=0.65
    )))

    if pipeline == 'novasonic':
        nova_voice = resolve_nova_sonic_voice(language, voice)
        system_prompt = build_system_prompt("male" if nova_voice in NOVA_SONIC_MALE_VOICES else "female")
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

        tools = create_pipecat_tools(get_tools())
        for tool_func in tools:
            llm.register_direct_function(tool_func, cancel_on_interruption=False)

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
        agent = Agent(
            system_prompt=build_system_prompt(),
            model=LLM_MODEL,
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
                context_aggregator.user(),
                StrandsAgentsProcessor(agent),
                ThinkingTagFilter(),
                ToolCallInterceptor(agent),
                tts,
                transport.output(),
                context_aggregator.assistant(),
            ]
        )

    task = PipelineTask(
        task_pipeline,
        params=PipelineParams(
            enable_metrics=True,
            enable_usage_metrics=True,
            audio_in_sample_rate=SAMPLE_RATE,
            audio_out_sample_rate=SAMPLE_RATE,
            observers=[LLMLogObserver()],
        ),
    )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        logger.info(f"Client connected to '{pipeline}' pipeline")
        greeting = LANGUAGE_GREETINGS.get(language, LANGUAGE_GREETINGS['english'])
        await task.queue_frames([LLMRunFrame() if pipeline == 'novasonic' else TTSSpeakFrame(greeting)])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Pipecat Client disconnected")
        await task.cancel()

    @transport.event_handler("on_session_timeout")
    async def on_session_timeout(transport, client):
        logger.info(f"Entering in timeout for {client.remote_address}")
        await task.cancel()

    @task.event_handler("on_pipeline_error")
    async def on_pipeline_error(task, frame):
        logger.error(f"Pipeline error: {frame}")

    runner = PipelineRunner(handle_sigint=False, force_gc=True)
    await runner.run(task)
    logger.info("After RUN TASK: Pipeline completed")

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
    if not validate_websocket_auth(websocket.query_params):
        logger.error(f"Authentication failed.")
        await websocket.close(code=403)
        return

    await websocket.accept()
    logger.info(f"WebSocket connection accepted")

    pipeline = websocket.query_params.get("pipeline")
    language = websocket.query_params.get("language") or "english"
    voice = websocket.query_params.get("voice")

    if pipeline not in PIPELINES or language not in LANGUAGE_GREETINGS:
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
    config = uvicorn.Config(app, host="0.0.0.0", port=8080)
    server = uvicorn.Server(config)
    await server.serve()

if __name__ == "__main__":
    asyncio.run(main())
