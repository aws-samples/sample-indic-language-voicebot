# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import os
from loguru import logger
import jwt
import requests

USER_POOL_ID =  os.environ["USER_POOL_ID"]
APP_CLIENT_ID =  os.environ["APP_CLIENT_ID"]
REGION = os.environ["AWS_DEFAULT_REGION"]

COGNITO_ISSUER = f"https://cognito-idp.{REGION}.amazonaws.com/{USER_POOL_ID}"

# Created once per process: PyJWKClient caches Cognito's signing keys (JWKS) and only
# refetches them when the cache expires or a token arrives with an unknown key id.
_jwks_client = jwt.PyJWKClient(f"{COGNITO_ISSUER}/.well-known/jwks.json", cache_jwk_set=True, lifespan=3600)

# The browser sends the Cognito ID token in the Sec-WebSocket-Protocol header rather than the
# URL, so it doesn't end up in access logs. It offers two subprotocols: AUTH_SUBPROTOCOL, which
# the server echoes back, and AUTH_TOKEN_PREFIX + <id token>, which is never echoed.
AUTH_SUBPROTOCOL = "voicebot"
AUTH_TOKEN_PREFIX = "auth."


def get_token_from_subprotocols(subprotocols: list[str]) -> str | None:
    """Returns the ID token offered as an `auth.<token>` WebSocket subprotocol, if any."""
    for protocol in subprotocols or []:
        if protocol.startswith(AUTH_TOKEN_PREFIX):
            return protocol[len(AUTH_TOKEN_PREFIX):] or None
    return None


def verify_cognito_id_token(id_token: str) -> dict | None:
    """
    Verifies a Cognito ID token (signature, expiry, issuer, audience, token_use) and returns
    its claims, or None if it is invalid. Blocking on a JWKS cache miss, so call it via
    asyncio.to_thread from async code.
    """
    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256"],
            audience=APP_CLIENT_ID,
            issuer=COGNITO_ISSUER,
            options={"require": ["exp", "iat", "sub"]},
        )
    except Exception as e:
        logger.info(f"Rejected Cognito JWT: {e.__class__.__name__}: {e}")
        return None

    if claims.get("token_use") != "id":
        logger.info("Rejected Cognito JWT: not an ID token")
        return None

    return claims

def update_credentials():
    """
    Updates AWS credentials by fetching from ECS container metadata endpoint.
    Used in containerized environments to maintain fresh credentials.
    """
    try:
        uri = os.environ.get("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
        if uri:
            print("Fetching fresh AWS credentials for Bedrock client", flush=True)
            response = requests.get(f"http://169.254.170.2{uri}")
            if response.status_code == 200:
                creds = response.json()
                os.environ["AWS_ACCESS_KEY_ID"] = creds["AccessKeyId"]
                os.environ["AWS_SECRET_ACCESS_KEY"] = creds["SecretAccessKey"]
                os.environ["AWS_SESSION_TOKEN"] = creds["Token"]
                print("AWS credentials refreshed successfully", flush=True)
            else:
                print(f"Failed to fetch fresh credentials: {response.status_code}", flush=True)
    except Exception as e:
        print(f"Error refreshing credentials: {str(e)}", flush=True)