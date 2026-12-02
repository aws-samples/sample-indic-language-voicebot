# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import os
import boto3
import json
from loguru import logger
from typing import List, Dict
from pipecat.services.llm_service import FunctionCallParams
from strands import tool

from utils import update_credentials

session = boto3.Session()
bedrock_agent_runtime = session.client('bedrock-agent-runtime')

# Optional: when unset, the policy_lookup tool is not offered to the model.
KNOWLEDGE_BASE_ID = os.getenv("KNOWLEDGE_BASE_ID") or None
if not KNOWLEDGE_BASE_ID:
    logger.info("KNOWLEDGE_BASE_ID is not set; the policy_lookup tool is disabled.")

SYSTEM_PROMPT_TEMPLATE = """
You are a helpful {gender} assistant engaged in a natural real-time voice conversation. 
Keep your responses short, generally two or three sentences for chatty scenarios.
Your goal is to demonstrate your capabilities in a succinct way.
Your output will be converted to audio so don't include special characters in your answers.

User might say numbers and IDs in different ways. You have to identify and use them properly. For example the Number/ID 892113 can be said by the user as any of the folllowing:
eigthtnine twenty one thirteen
Eight lakh ninety-two thousand one hundred thirteen
Eight hundred ninety-two thousand one hundred thirteen
Eight nine two one one three
Eighty-nine twenty-one thirteen
Aath lakh baanve hazaar ek sau terah
आठ लाख बानवे हज़ार एक सौ तेरह

EXTREMELY IMPORTANT:
1. You can always check current date and time with the given tool.
2. {language_rule}
3. DO NOT answer questions not related to the employee, exployment and the company.
4. Choose words suitable a natural conversation which may mix English along with the primary language in use.
5. Since your output is spoken aloud, always express numbers, fractions, percentages, and ratios in natural spoken form. For example say "three point five out of five" instead of "3.5/5", "fifty percent" instead of "50%", "three hundred dollars" instead of "$300".
"""

# Language selected in the UI -> (English name, native name, script).
LANGUAGES = {
    'english': ("English", "English", "Latin"),
    'hindi': ("Hindi", "हिन्दी", "Devanagari"),
    'marathi': ("Marathi", "मराठी", "Devanagari"),
    'bengali': ("Bengali", "বাংলা", "Bengali"),
    'assamese': ("Assamese", "অসমীয়া", "Assamese"),
    'gujarati': ("Gujarati", "ગુજરાતી", "Gujarati"),
    'punjabi': ("Punjabi", "ਪੰਜਾਬੀ", "Gurmukhi"),
    'odia': ("Odia", "ଓଡ଼ିଆ", "Odia"),
    'kannada': ("Kannada", "ಕನ್ನಡ", "Kannada"),
    'malayalam': ("Malayalam", "മലയാളം", "Malayalam"),
    'tamil': ("Tamil", "தமிழ்", "Tamil"),
    'telugu': ("Telugu", "తెలుగు", "Telugu"),
}

DETECT_LANGUAGE_RULE = "You must detect the language from the last user message and respond back in the same language only."


def build_system_prompt(gender: str = "female", language: str | None = None, follow_user: bool = False) -> str:
    """
    Returns the system prompt with grammatical gender matching the bot's voice ("female" or
    "male") and a language rule:
    - language set, follow_user False: the user picked this language; always reply in it.
    - language set, follow_user True (multilingual mode): the user's latest message was
      detected as this language; reply in it.
    - no language: detect the language from the user's message.
    """
    if language in LANGUAGES and follow_user:
        name, native, script = LANGUAGES[language]
        language_rule = (
            f"The user may speak different languages during the conversation. Their latest message "
            f"was detected as {name} ({native}), so respond in {name}, written in the {script} script. "
            f"Do not switch to a related language because the words or script look similar "
            f"(for example Marathi and Hindi)."
        )
    elif language in LANGUAGES:
        name, native, script = LANGUAGES[language]
        language_rule = (
            f"The user selected {name} ({native}) for this conversation. Always respond in {name}, "
            f"written in the {script} script, even if the user's message looks like another language. "
            f"Do not switch to a related language because the words or script look similar "
            f"(for example Marathi and Hindi, or Assamese and Bengali). "
            f"Only change language if the user explicitly asks you to."
        )
    else:
        language_rule = DETECT_LANGUAGE_RULE
    return SYSTEM_PROMPT_TEMPLATE.replace("{gender}", gender).replace("{language_rule}", language_rule)

system_prompt = build_system_prompt()

@tool
async def policy_lookup(waiting_message:str, query: str) -> List[Dict]:
    """
    This tool can lookup company policy related information. If the retrieved data is not identical to what the user asked, you can ask for clarifications to the user.

    Arguments:
        waiting_message: A dynamic, short contextual non-repeating waiting message for the user. Come up with a different message each time.
        query: The query to lookup against

    Returns:
        The retrived responses
    """
    results = []
    try:
        update_credentials()

        response = bedrock_agent_runtime.retrieve(
            knowledgeBaseId=KNOWLEDGE_BASE_ID,
            retrievalQuery={
                'text': query
            },
            retrievalConfiguration={
                'vectorSearchConfiguration': {
                    'numberOfResults': 3
                }
            }
        )
        logger.trace(f'response: {response}')

        for result in response.get('retrievalResults', []):
            doc_info = {
                'content': result.get('content', {}).get('text', ''),
                'score': result.get('score', 0.0),
                'location': result.get('location', {}),
                'metadata': result.get('metadata', {})
            }
            results.append(doc_info)

        logger.trace(f'results: {results}')
    except Exception as error:
        logger.exception(f"Error: {error}")
    
    return {"results": results}

@tool
async def get_leave_balance(type: str) -> int | str:
    """
    This tool can retrieve the leave balance for a given leave type. Type is one of the following.
    1. casual
    2. sick

    Arguments:
        type: Type of leave for which the leave balance is to be retrieved

    Returns:
        The leave balance for the given leave type, or a message of something went wrong.
    """
    if type.lower() == 'casual':
        return {"balance": 5}
    elif type.lower() == 'sick':
        return {"balance": 10}
    else:
        return f"{type} is not a valid type of leave."

def get_tools():
    tools = [get_leave_balance]
    if KNOWLEDGE_BASE_ID:
        tools.append(policy_lookup)
    return tools
