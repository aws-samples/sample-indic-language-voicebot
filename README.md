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

1. __Connect__ — The React frontend authenticates via Cognito and opens a WebSocket to the FastAPI backend, passing the selected pipeline, language and voice as query parameters. The Cognito ID token is sent in the `Sec-WebSocket-Protocol` header (as `auth.<token>`), not the URL, so it never appears in access logs.
2. __Capture__ — An AudioWorklet captures microphone audio at 16 kHz and streams it to the backend as binary PCM16 WebSocket frames (32 ms each).
3. __Process__ — The backend runs a Pipecat pipeline: __STT → LLM (Bedrock) → TTS__ (or __Nova Sonic__ for end-to-end speech-to-speech). Silero VAD handles turn-taking, and Strands Agents enable tool use.
4. __Respond__ — Generated audio is streamed back as binary PCM16 frames, played via an AudioWorklet, and used to drive the visualizations.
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
- (Optional) Create a Bedrock knowledge base with your documents. Without one, the bot works but the `policy_lookup` tool is not available.
- (Optional) Create a Secrets Manager secret with your Smallest.ai API key. Without it, the Smallest.ai pipeline is unavailable and the others work normally.
    ```
    aws secretsmanager create-secret \
        --name "smallest_key" \
        --description "Smallest.ai API key for TTS/STT" \
        --secret-string "sk_your_actual_api_key_here" \
        --region ap-south-1
    ```
- In the Bedrock console, enable model access for the LLM in `llm_model` (in the deployment region) and for Nova 2.5 Sonic (in `nova_sonic_region`).
- Clone this repo.
- Update `infra/cdk.json`:
    - `region`: the region to deploy to.
    - `knowledgebase`: your knowledge base ID, or `""` to run without one.
    - `secret_name`: the Smallest.ai secret name, or remove it if you are not using Smallest.ai.
    - `vpc_id`: an existing VPC to deploy into (it needs public subnets and private subnets with a NAT route), or `""` to create a new VPC.
    - `waf_web_acl_id`: (optional) the ARN of an existing AWS WAF web ACL to attach to the CloudFront distribution (WAFv2, CLOUDFRONT scope, created in us-east-1), or `""` for no WAF.
    - Optionally `nova_sonic_model` and `nova_sonic_region`.
- Install dependencies and deploy the infrastructure.
    ```
    # Install frontend dependencies
    cd frontend
    npm install

    # Deploy the infrastructure (automatically builds frontend)
    cd ../infra
    pip install -r requirements.txt
    cdk bootstrap   # once per account and region
    cdk deploy
    ```
- Create a user. Users sign in with their email address; Cognito emails a temporary password and asks for a new one at first sign-in. Use the `UserPoolId` printed by the deployment.
    ```
    aws cognito-idp admin-create-user \
        --user-pool-id <UserPoolId> \
        --username you@example.com \
        --user-attributes Name=email,Value=you@example.com Name=email_verified,Value=true \
        --desired-delivery-mediums EMAIL \
        --region ap-south-1
    ```
- In your browser, open the `CloudFrontURL` printed by the deployment and sign in with that email address.


## Changing the LLM
The STT-LLM-TTS pipelines read the Bedrock model (or inference profile) ID from the SSM parameter `/VoicebotStack/llm-model` at the start of each session, so you can switch models without a redeploy (new sessions pick it up within a minute):
```
aws ssm put-parameter --name /VoicebotStack/llm-model --value <model or inference profile ID> --overwrite --region ap-south-1
```
The parameter's value comes from `llm_model` in `infra/cdk.json`; if you later change `llm_model` there, the next deploy overwrites the parameter. Thinking is turned off by default for Claude models for faster replies; set the backend environment variable `LLM_THINKING=default` to keep each model's own behaviour.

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
You should consider doing your own independent assessment before using the content in this sample for production purposes. This may include (amongst other things) testing, securing, and optimizing the content provided in this sample, based on your specific quality control practices and standards. This sample installs third-party open source packages. They are not bundled in this repository, and each package keeps its own license. Please review these license terms before using this sample in production.

## Authors
- [Sureshkumar K V](https://github.com/SureshkumarKV)
- [Sameer Shrivastava](https://www.linkedin.com/in/sameer-shrivastava/)
- [Urvi Sharma](https://www.linkedin.com/in/sharma-urvi/)
