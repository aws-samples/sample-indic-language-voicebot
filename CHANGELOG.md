# Changelog

## [Unreleased]

### Changed
- Upgraded pipecat-ai from 1.3.0 to 1.15.0 and moved service configuration to the `Settings` API
- Nova Sonic now uses Amazon Nova 2.5 Sonic (`amazon.nova-2-5-sonic`); model and region are configurable via `nova_sonic_model` / `nova_sonic_region` in `infra/cdk.json`
- LLM text now streams to TTS as it is generated; `<thinking>` blocks are filtered on the fly instead of buffering the whole response
- Tool waiting messages are spoken via `TTSSpeakFrame` so they play immediately, even mid-response
- Cognito ID token moved from the WebSocket URL to the `Sec-WebSocket-Protocol` header so it no longer appears in access logs; only the user's `sub` is logged instead of all token claims
- Cognito signing keys (JWKS) are cached across connections instead of fetched on every connect
- Audio is sent as binary PCM16 WebSocket frames instead of base64 JSON (about 33% less data); mic capture uses an AudioWorklet instead of the deprecated ScriptProcessorNode, in 32 ms chunks instead of 256 ms
- Migrated from deprecated `PipelineTask`/`PipelineRunner`/`register_direct_function` to `PipelineWorker`/`WorkerRunner` and context-advertised tools

### Added
- LLM model ID is read from the SSM parameter `/<stack>/llm-model` at the start of each session (cached 60 s), so the model can be switched without a redeploy; `LLM_MODEL` remains the fallback
- Thinking is turned off by default (`LLM_THINKING=off`) for Claude models that think by default, for faster first replies (`between_tools` on Claude Sonnet 5.5; not possible on Claude Opus 5.5)
- Multilingual mode. Smallest.ai: "Multilingual" options for North Indian (English, Hindi, Gujarati, Marathi, Bengali, Odia) and South Indian (English, Tamil, Telugu, Kannada, Malayalam; beta) languages use Smallest's language detection; each reply follows the detected language and the TTS voice switches to match. Nova Sonic: "Multilingual: English, Hindi" lets the model follow the user (default voice kiara; arjun, tiffany and matthew selectable)
- Voice selector for Nova Sonic in the settings dialog; the system prompt's grammatical gender follows the selected voice
- Noise handling: RNNoise suppression on incoming audio (`pipecat-ai[rnnoise]`), browser noise suppression and echo cancellation on the mic, and Silero VAD `min_volume` raised from 0.65 to 0.75
- Stack output `UserPoolId`, used by the user-creation command in the README
- Knowledge base is optional: without `knowledgebase` in `cdk.json`, the `policy_lookup` tool and its IAM permission are left out
- Session limits: idle timeout (`IDLE_TIMEOUT_SECS`, default 180) and maximum session length (`MAX_SESSION_SECS`, default 900), reported to the frontend with close code 4408

### Fixed
- Smallest.ai TTS failing after the pipecat upgrade: its default model changed to `lightning_v3.1_pro`, where the old voice IDs don't exist. The model is now pinned and each language has its own voice (Bengali male, others female); the prompt's gender follows the voice
- Smallest.ai pipeline now also offers Marathi, Malayalam, Telugu, Punjabi and Odia
- Replies sometimes came back in a different language than the one selected (e.g. Hindi when Marathi was chosen): the system prompt now names the selected language and its script instead of asking the model to detect it
- Marathi and Punjabi greetings used masculine verb forms; now feminine to match the assistant persona
- Sign-in is by email only: the user pool uses email as the username (case-insensitive) and the login form asks for email, instead of a separate username that had to be set to the email address
- `LLMLogObserver` was silently ignored (passed inside `PipelineParams`); it is now registered on the worker
- The microphone is opened once per session instead of twice, and released when the session ends
- Spectrum visualisation read past the end of the frequency data at a 16 kHz sample rate
- Backend no longer fails to start when the Smallest.ai secret is missing; the Smallest pipeline reports itself as unavailable instead
- `policy_lookup` no longer raises when the knowledge base call fails
- Stale saved settings no longer crash the settings dialog

### Security
- Backend base image is pulled from Amazon ECR Public (`public.ecr.aws/docker/library/python:3.12-slim`) instead of Docker Hub

### Removed
- pjsip build and port 5060 from the backend Docker image
- Unused `aioboto3` dependency

## [0.2.0] - 2026-06-16

### Changed
- Upgraded pipecat-ai from 0.0.102 to 1.3.0
- Replaced custom Smallest AI STT/TTS vendors with pipecat built-in services (`pipecat.services.smallest`)
- Removed custom Nova Sonic patch in favor of pipecat's built-in `pipecat.services.aws.nova_sonic`

### Fixed
- Nova Sonic tool calls not responding on first attempt due to race condition between TranscriptionUserTurnStartStrategy and tool result delivery
- Configured user turn strategy with `enable_interruptions=True, enable_user_speaking_frames=False` to allow both tool results and barge-in interruptions to work correctly

### Improved
- Optimized system prompt for better Hindi/Hinglish responses with proper script detection, natural number formatting, and feminine verb forms
- Added steering criteria for language matching, conciseness, and spoken-form numbers

### Removed
- `vendors/` folder (custom Smallest STT/TTS implementations)
- `patch/` folder (custom Nova Sonic LLM patch)

## [0.1.0] - 2026-03-12

### Added
- Real-time multilingual voice assistant with support for Hindi, Bengali, Tamil, Telugu, Kannada, Malayalam, Marathi, Gujarati, Odia, Punjabi, Assamese, and English
- Pipecat-based pipeline with pluggable STT → LLM → TTS architecture
- Amazon Nova Sonic speech-to-speech integration
- Smallest AI STT/TTS for broader Indic language coverage
- React frontend with 3D animated avatar and spectrogram visualizations
- FastAPI WebSocket backend for real-time bidirectional audio streaming
- Silero VAD for natural turn-taking and interruption handling
- Tool-calling support via Strands Agents and Pipecat function calling
- AWS CDK infrastructure for VPC, ECS, and Cognito-based authentication
