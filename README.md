# Introduction

A real-time, multilingual voice assistant prototype that enables natural spoken conversations in multiple Indic languages — including Hindi, Bengali, Tamil, Telugu, Kannada, Malayalam, Marathi, Gujarati, Odia, Punjabi, and Assamese — as well as English.

The application is built on the __Pipecat__ open-source framework and leverages __AWS services__ (Amazon Bedrock for LLM, Amazon Transcribe for STT, Amazon Polly for TTS, and Amazon Nova Sonic for speech-to-speech) alongside third-party providers like __Smallest AI__ for broader Indic language STT/TTS coverage. A __React__ frontend connects to a __FastAPI__ backend over WebSocket, streaming audio in real time for low-latency, interactive voice conversations. The infrastructure is defined as code using __AWS CDK__ for easy deployment.


__Key Features:__

- Real-time bidirectional audio streaming via WebSocket
- Support for multiple Indic languages 
- Pluggable STT/TTS pipeline — switch between AWS-native services, Smallest AI, or Amazon Nova Sonic
- Tool-calling support (e.g., weather lookup) powered by Strands Agents and Pipecat function calling
- Voice Activity Detection (VAD) using Silero for natural turn-taking
- Capability to handle interruptions
- 3D animated avatar or spectogram on the frontend
- Dynamic, contextual waiting message for tools that take longer time to process
- AWS CDK infrastructure for VPC, ECS, and Cognito-based authentication

## Architecture

![Architecture](architecture.png)

## Data Flow

1. __Connect__ — The React frontend authenticates via Cognito and opens a WebSocket to the FastAPI backend, passing the selected pipeline and language.
2. __Capture__ — The browser captures microphone audio at 16 kHz, encodes it as base64 PCM16, and streams it to the backend over WebSocket.
3. __Process__ — The backend runs a Pipecat pipeline: __STT → LLM (Bedrock) → TTS__ (or __Nova Sonic__ for end-to-end speech-to-speech). Silero VAD handles turn-taking, and Strands Agents enable tool use.
4. __Respond__ — Generated audio is streamed back to the frontend, played via an AudioWorklet, and used to drive the visualizations.
5. __Interrupt__ — If the user speaks mid-response, VAD triggers an interruption that stops playback immediately.

## Prerequisites

### Required Tools for Development & Deployment
- **Python 3.12+** with pip
- **Node.js 22+** with npm
- **AWS CLI** configured with appropriate credentials
- **AWS CDK** (`npm install -g aws-cdk`)
- **Docker** (for local testing and CDK deployments)
- **Git**

### AWS Account Requirements
- Active AWS account with admin permissions
- Development machine with above tools installed or optionally create a new Ubuntu EC2 machine and install above tools

### Other Requirements
- **Smallest.ai API Key** (optional, alternative to AWS STT/TTS). Without it, the Smallest.ai pipeline is unavailable and the others work normally.

## Setting up
- In your AWS account, create a Bedrock knowledgebase and a secret in the Secret manager.
AWS CLI command to create secret for Smallest.ai
```
aws secretsmanager create-secret \
    --name "smallest_key" \
    --description "Smallest.ai API key for TTS/STT" \
    --secret-string "sk_your_actual_api_key_here" \
    --region ap-south-1
```
- Clone this repo to an Ubuntu machine.
- Update the infra/cdk.json with the knowledgebase ID and secret name. Remove `secret_name` if you are not using Smallest.ai. Optionally set `nova_sonic_model` and `nova_sonic_region` (Nova 2.5 Sonic is available in us-east-1, us-west-2, eu-north-1 and ap-northeast-1).
- Install frontend dependencies and deploy the infrastructure.
    ```
    # Install frontend dependencies
    cd frontend
    npm install

    # Deploy the infrastructure (automatically builds frontend)
    cd ../infra
    pip install -r requirements.txt
    cdk deploy
    ```
- In your AWS account, find the Cognito Userpool created by the above deployment and add a user. When creating user, use your full email id in username field. 
- In your browser, access the endpoint given by the deployment command above and login with the email id that you used to create the user.

## Customizing
To change the behaviour of the bot, you can edit the prompt and the set of tools in the `backend/usecase.py` file. You may also want to load the rigth set of files into the Bedrock knowledgebase for the bot to answer correctly based on facts. Remember to re-deploy after your changes.

## Tearing down
- In your AWS account, delete the Bedrock knowledgebase and the secret in the Secret manager.
- Run the following commands to remove the backend.
    ```
    cd infra
    cdk destroy
    ```

## Disclaimer
You should consider doing your own independent assessment before using the content in this sample for production purposes. This may include (amongst other things) testing, securing, and optimizing the content provided in this sample, based on your specific quality control practices and standards.

## Authors
- [Sureshkumar K V](https://github.com/SureshkumarKV)
- [Sameer Shrivastava](https://www.linkedin.com/in/sameer-shrivastava/)
