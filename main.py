# this is the main file it routes to different files depending on ction and message type 


import importlib.util
import hashlib
import json
import logging
import re
import sys
import threading
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv
from flask import Flask, jsonify, request, send_from_directory
import os
import requests
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, DuplicateKeyError, ServerSelectionTimeoutError



load_dotenv(override=False)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)
for noisy_logger_name in ("httpx", "httpcore", "google", "groq"):
    logging.getLogger(noisy_logger_name).setLevel(logging.WARNING)



WORKERS_DIR = Path(__file__).resolve().parent / "ai-workers"
PROMPT_DIR = Path(__file__).resolve().parent / "prompt"

# The project is distributed as three files. Worker modules and prompt files are
# restored automatically from these embedded sources at startup.
_EMBEDDED_FILES = {'ai-workers/media.py': '# here lays the code responsible for image scanning, reading, and Gemini-based media analysis.\n# this file converts the sent image to bytes and forwards it to the Gemini model for analysis uses gemini-2.5-flash model to anaylze the images \n\n\nimport hashlib\nimport logging\nimport os\nimport uuid\nfrom datetime import datetime, timezone\nimport requests\nfrom dotenv import load_dotenv\nfrom google import genai\nfrom google.genai import types\n\nload_dotenv(override=False)\n\nlogging.basicConfig(level=logging.INFO)\nlogger = logging.getLogger(__name__)\nGEMINI_API_KEY = os.getenv("GEMINI_API_KEY")\nMEDIA_LIMIT = int(os.getenv("MEDIA_LIMIT", "15"))\nGRAPH_API_VERSION = os.getenv("GRAPH_API_VERSION", "v21.0")\nCLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME", "")\nCLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY", "")\nCLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET", "")\nCLOUDINARY_FOLDER = os.getenv("CLOUDINARY_FOLDER", "instagram-media")\n\n\ngemini_client = None\nif GEMINI_API_KEY:\n    gemini_client = genai.Client(api_key=GEMINI_API_KEY)\nelse:\n    logger.error("GEMINI_API_KEY not set")\n\n\ndef _download_media_source(media_source: str, return_mime: bool = False):\n    try:\n        if media_source.startswith(("http://", "https://")):\n            response = requests.get(media_source, timeout=20)\n            response.raise_for_status()\n            mime_type = response.headers.get("Content-Type", "application/octet-stream")\n            if return_mime:\n                return response.content, mime_type\n            return response.content\n\n        access_token = os.getenv("INSTAGRAM_ACCESS_TOKEN")\n        headers = {}\n        if access_token:\n            headers["Authorization"] = "Bearer " + access_token\n        url = f"https://graph.instagram.com/{GRAPH_API_VERSION}/{media_source}"\n        response = requests.get(url, headers=headers, timeout=20)\n        response.raise_for_status()\n        media_data = response.json()\n        media_url = media_data.get("url")\n        mime_type = media_data.get("mime_type", "")\n        file_size = media_data.get("file_size", 0)\n        #  set max file size to 5mb \n        max_size_bytes = 5 * 1024 * 1024 \n\n        if file_size and file_size > max_size_bytes:\n            logger.warning("Media size %s exceeds 5MB limit.", file_size)\n            return (None, None) if return_mime else None\n\n        if not media_url:\n            return (None, None) if return_mime else None\n\n        media_response = requests.get(media_url, headers=headers, timeout=20)\n        media_response.raise_for_status()\n        if return_mime:\n            return media_response.content, mime_type or media_response.headers.get("Content-Type", "application/octet-stream")\n        return media_response.content\n    except Exception as exc:\n        logger.error("Error downloading Instagram media: %s", exc)\n        return (None, None) if return_mime else None\n\n\ndef _upload_media_to_cloudinary(media_content: bytes, mime_type: str) -> str | None:\n    if not CLOUDINARY_CLOUD_NAME or not CLOUDINARY_API_KEY or not CLOUDINARY_API_SECRET:\n        return None\n\n    timestamp = str(int(datetime.now(timezone.utc).timestamp()))\n    public_id = uuid.uuid4().hex\n    upload_url = f"https://api.cloudinary.com/v1_1/{CLOUDINARY_CLOUD_NAME}/auto/upload"\n\n    signature_parts = [f"folder={CLOUDINARY_FOLDER}", f"public_id={public_id}", f"timestamp={timestamp}"]\n    signature_base = "&".join(signature_parts)\n    signature = hashlib.sha1(f"{signature_base}{CLOUDINARY_API_SECRET}".encode("utf-8")).hexdigest()\n\n    try:\n        response = requests.post(\n            upload_url,\n            data={\n                "api_key": CLOUDINARY_API_KEY,\n                "folder": CLOUDINARY_FOLDER,\n                "public_id": public_id,\n                "signature": signature,\n                "timestamp": timestamp,\n            },\n            files={"file": (f"{public_id}", media_content, mime_type)},\n            timeout=120,\n        )\n    except Exception as exc:\n        logger.error("Cloudinary media upload failed: %s", exc)\n        return None\n\n    if response.status_code >= 400:\n        logger.error("Cloudinary media upload failed (%s): %s", response.status_code, response.text)\n        return None\n\n    try:\n        payload = response.json()\n    except Exception:\n        logger.error("Cloudinary media upload returned a non-JSON response")\n        return None\n\n    secure_url = payload.get("secure_url") if isinstance(payload, dict) else None\n    if isinstance(secure_url, str) and secure_url:\n        return secure_url\n\n    logger.error("Cloudinary media upload response did not include a secure_url")\n    return None\n\n\ndef get_media_part(media_source, return_mime=False):\n    downloaded = _download_media_source(media_source, return_mime=True)\n    if not downloaded:\n        return None\n\n    media_content, mime_type = downloaded\n    if not isinstance(media_content, bytes) or not media_content:\n        return None\n\n    if not isinstance(mime_type, str) or not mime_type:\n        mime_type = "application/octet-stream"\n\n    try:\n        cloudinary_url = _upload_media_to_cloudinary(media_content, mime_type)\n        if cloudinary_url:\n            return types.Part.from_uri(file_uri=cloudinary_url, mime_type=mime_type)\n\n        return types.Part.from_bytes(data=media_content, mime_type=mime_type)\n    except Exception as exc:\n        logger.error("Error creating Part from media: %s", exc)\n        return None\n\n\ndef analyze_media_with_context(\n    user_id: str,\n    system_prompt: str,\n    conversation_history: list,\n    media_part,\n    user_text: str = "",\n    make_user_safe_error=None,\n) -> str:\n    friendly_failure = "Sorry — I\'m having trouble replying right now. Please try again in a moment."\n\n    if not gemini_client or media_part is None:\n        return friendly_failure\n\n    try:\n        contents = []\n        for item in conversation_history:\n            role = "user" if item.get("sender_type") == "user" else "model"\n            contents.append({"role": role, "parts": [{"text": item.get("message", "")} ]})\n\n        user_parts = []\n        if user_text:\n            user_parts.append({"text": user_text})\n        user_parts.append(media_part)\n\n        contents.append({"role": "user", "parts": user_parts})\n\n        completion = gemini_client.models.generate_content(\n            model="gemini-2.5-flash",\n            contents=contents,\n            config=types.GenerateContentConfig(system_instruction=system_prompt),\n        )\n\n        ai_text = (completion.text or "").strip()\n        return ai_text or friendly_failure\n\n    except Exception as exc:\n        error_msg = str(exc)\n        if "429" in error_msg or "RESOURCE_EXHAUSTED" in error_msg.upper() or "QUOTA" in error_msg.upper() or "503" in error_msg or "SERVICE UNAVAILABLE" in error_msg.upper():\n            logger.warning("Gemini media analysis hit rate/quota limits.")\n\n        if make_user_safe_error:\n            return make_user_safe_error("ERR400")\n        return friendly_failure\n\n\ndef check_media_rate_limit(user_id, db_collection):\n    if db_collection is None:\n        return True\n\n    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)\n    count = db_collection.count_documents(\n        {\n            "user_id": user_id,\n            "message_type": {"$in": ["image", "document", "audio", "video", "share", "reel"]},\n            "timestamp": {"$gte": today},\n        }\n    )\n\n    return count < MEDIA_LIMIT', 'ai-workers/fallback.py': '\n# This fallback runs when Gemini fails or is rate limited.\n\nimport os\nimport logging\nimport time\nfrom groq import Groq\nGROQ_API_KEY = os.getenv("GROQ_API_KEY")\nGROQ_FALLBACK_MODEL = os.getenv("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b")\nfallback_client = None\nif GROQ_API_KEY:\n    try:\n        fallback_client = Groq(api_key=GROQ_API_KEY)\n        logging.info("200 Fallback AI service ready (Groq)")\n    except Exception as e:\n        logging.error("Fallback AI service failed: %s", e)\nelse:\n    logging.warning("No Groq API key configured for fallback")\n\ndef generate_fallback_reply_with_context(user_id: str, user_text: str, history: list, system_prompt: str) -> str:\n\n\n    friendly_failure = "Sorry — I\'m having trouble replying right now. Please try again in a moment."\n\n    if not fallback_client:\n        return friendly_failure\n\n\n\n\n\n\n    # Build messages once\n    messages = [{"role": "system", "content": system_prompt}]\n    for h in history:\n        role = "user" if h["sender_type"] == "user" else "assistant"\n        if h.get("conversation_id") == f"chat_{user_id}":\n            messages.append({"role": role, "content": h["message"]})\n    messages.append({"role": "user", "content": user_text})\n\n    MAX_RETRIES = int(os.getenv("FALLBACK_MAX_RETRIES", "3"))\n    backoff_base = float(os.getenv("FALLBACK_BACKOFF_BASE", "0.5"))\n\n    for attempt in range(1, MAX_RETRIES + 1):\n        try:\n            completion = fallback_client.chat.completions.create(\n                model=GROQ_FALLBACK_MODEL,\n                messages=messages,\n            )\n            ai_text = getattr(getattr(completion, "choices", [None])[0], "message", None)\n            ai_text = getattr(ai_text, "content", "") if ai_text is not None else ""\n            ai_text = ai_text.strip() if ai_text else ""\n            return ai_text or friendly_failure\n        except Exception as e:\n            resp = getattr(e, "response", None)\n            status = getattr(resp, "status_code", None)\n            body = getattr(resp, "text", None)\n            logging.warning("Fallback Groq attempt %s/%s failed: %s (status=%s)", attempt, MAX_RETRIES, e, status)\n            if attempt < MAX_RETRIES:\n                sleep_t = backoff_base * (2 ** (attempt - 1))\n                time.sleep(sleep_t)\n                continue\n            # final failure: log details and return friendly failure\n            try:\n                if resp is not None:\n                    logging.error("Fallback Groq Error: %s (status=%s, body=%s)", e, status, body)\n                else:\n                    logging.exception("Fallback Groq Error")\n            except Exception:\n                logging.exception("Fallback Groq Error (logging failed)")\n            return friendly_failure\n\n    # Fallback: ensure we always return a string\n    return friendly_failure', 'ai-workers/gemini.py': '\n# Gemini generates the primary response; fallback.py handles Groq fallback responses.\n\nimport logging\nimport os\nfrom typing import Callable\nfrom dotenv import load_dotenv\nfrom google.genai import types\nimport media\nfrom fallback import generate_fallback_reply_with_context\n\n\n\n\nload_dotenv(override=False)\n\nlogging.basicConfig(level=logging.INFO)\nlogger = logging.getLogger(__name__)\n# this is the limit of history conversations to be attached on the prompt being sent the more the limit the better the ai is relatable to the situatin but remmber there is a prompt wording  limit i think \nMEMORY_LIMIT = int(os.getenv("MEMORY_LIMIT", "4"))\n\ngemini_client = media.gemini_client\nif gemini_client:\n    logger.info("200 AI service ready (Gemini)")\nelse:\n    logger.error("No Gemini API key configured in media")\n\n\ndef generate_ai_reply_with_context(\n    user_id: str,\n    system_prompt: str,\n    conversation_history: list,\n    user_text: str = "",\n    media_part=None,\n    make_user_safe_error: Callable = None,\n) -> str:\n   \n    \n    default_reply = "Sorry — I\'m having trouble replying right now. Please try again in a moment."\n    \n    if not gemini_client:\n        return default_reply\n    \n    try:\n        # Build message history for Gemini\n        contents = []\n        for item in conversation_history:\n            role = "user" if item["sender_type"] == "user" else "model"\n            contents.append({"role": role, "parts": [{"text": item["message"]}]})\n        \n        #add the  current user message\n        user_parts = []\n        if user_text:\n            user_parts.append({"text": user_text})\n        if media_part:\n            user_parts.append(media_part)\n        \n        contents.append({"role": "user", "parts": user_parts})\n        \n        #i think the model is free with limit \n        completion = gemini_client.models.generate_content(\n            model="gemini-2.5-flash",\n            contents=contents,\n            config=types.GenerateContentConfig(system_instruction=system_prompt),\n        )\n        \n        ai_text = completion.text.strip()\n        return ai_text or default_reply\n        \n    except Exception as exc:\n        error_msg = str(exc)\n        if "429" in error_msg or "RESOURCE_EXHAUSTED" in error_msg.upper() or "QUOTA" in error_msg.upper() or "503" in error_msg or "SERVICE UNAVAILABLE" in error_msg.upper():\n            logger.warning("Gemini 429/503 error detected. Switching to fallback Groq AI.")\n            fallback_history = [\n                {\n                    "sender_type": item.get("sender_type"),\n                    "message": item.get("message", ""),\n                }\n                for item in conversation_history\n            ]\n            return generate_fallback_reply_with_context(\n                user_id,\n                user_text or "Media received.",\n                fallback_history,\n                system_prompt,\n            )\n        \n        error_handler = make_user_safe_error or (lambda code: "An error occurred. Please try again later.")\n        return error_handler("ERR400")\n', 'ai-workers/image.py': '# here we are using clouflare to generate images from user text we are using the flux-1-schnell model from cloudflare and if there is an error we return None and the main.py file will handle the error and send a message to the user that image generation is unavailable we are also using cloudinary for storing the generated images  you can use local storage if you want but what you cant do is  upload the image directly to graph api\n\n\n\n\n\nfrom __future__ import annotations\n\nimport base64\nimport logging\nimport os\n\nimport requests\n\nlogger = logging.getLogger(__name__)\n\nCLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()\nCLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()\nCLOUDFLARE_IMAGE_MODEL = os.getenv("CLOUDFLARE_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-schnell")\n\n\ndef _generate_ai_image(text: str) -> bytes | None:\n    if not CLOUDFLARE_ACCOUNT_ID or not CLOUDFLARE_API_TOKEN:\n        logger.error("Cloudflare credentials are missing; image generation is unavailable")\n        return None\n\n    url = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/run/{CLOUDFLARE_IMAGE_MODEL}"\n    try:\n        response = requests.post(\n            url,\n            headers={\n                "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",\n                "Content-Type": "application/json",\n            },\n            json={"prompt": text},\n            timeout=120,\n        )\n    except Exception:\n        logger.exception("Cloudflare image generation request failed")\n        return None\n\n    if response.status_code >= 400:\n        logger.error("Cloudflare image generation failed (%s): %s", response.status_code, response.text)\n        return None\n\n    content_type = (response.headers.get("Content-Type") or "").lower()\n    if "image/" in content_type:\n        return response.content\n\n    try:\n        payload = response.json()\n    except Exception:\n        logger.error("Cloudflare image generation returned non-image, non-JSON response")\n        return None\n\n    result = payload.get("result") if isinstance(payload, dict) else None\n    if isinstance(result, dict):\n        image_b64 = result.get("image") or result.get("image_base64") or result.get("data")\n        if isinstance(image_b64, str) and image_b64:\n            try:\n                return base64.b64decode(image_b64)\n            except Exception:\n                logger.exception("Failed to decode Cloudflare image bytes")\n                return None\n\n    logger.error("Cloudflare image generation returned no image bytes")\n    return None\n\n\ndef generate_image_bytes(text: str) -> bytes | None:\n    """Generate image bytes from user text."""\n    return _generate_ai_image(text)\n', 'ai-workers/profile.py': '# this file uses Groq api to create a small profile for user based on their recent messages and history this profile is then included in the prompt to give the info more info about the user before replying to give the ai more context \n\nimport logging\nimport os\nimport time\nfrom datetime import datetime, timezone\nfrom typing import Any, cast\n\nfrom groq import Groq\n\nlogger = logging.getLogger(__name__)\n\nGROQ_API_KEY = os.getenv("GROQ_API_KEY")\nGROQ_PROFILE_MODEL = os.getenv("GROQ_PROFILE_MODEL", "openai/gpt-oss-20b")\ngroq_client = None\nif GROQ_API_KEY:\n    try:\n        groq_client = Groq(api_key=GROQ_API_KEY)\n    except Exception as e:\n        logger.warning(f"Groq setup failed for user profile: {e}")\n\n\ndef _format_profile_facts(user_facts: dict, recent_messages: list, new_message: str, user_name: str | None) -> str:\n    lines = []\n\n    if user_name:\n        lines.append(f"User name: {user_name}")\n    elif user_facts.get("user_name"):\n        lines.append(f"User name: {user_facts.get(\'user_name\')}")\n\n    instagram_username = user_facts.get("username")\n    if instagram_username:\n        lines.append(f"Instagram handle: @{instagram_username}")\n\n    profile_pic = user_facts.get("profile_pic")\n    if profile_pic:\n        lines.append("Profile picture: available")\n\n    message_count = user_facts.get("message_count")\n    if message_count is not None:\n        lines.append(f"Observed messages: {message_count}")\n\n    if recent_messages:\n        lines.append("Recent user messages:")\n        for item in recent_messages:\n            message_text = item.get("message") or ""\n            message_type = item.get("message_type") or "text"\n            lines.append(f"- {message_type}: {message_text}")\n\n    if new_message:\n        lines.append(f"Latest user message: {new_message}")\n\n    return "\\n".join(lines) if lines else "No structured user facts available."\n\n\ndef update_user_profile_in_background(user_id: str, new_message: str, db, user_name: str | None = None):\n    if db is None:\n        return\n\n    #add a slight delay so it doesn\'t fire at the exact same millisecond as the main chat response you know so that they dont run at the same time \n    time.sleep(5)\n\n    try:\n        profile_collection = db["profiles"]\n        facts_collection = db["user_info"]\n        messages_collection = db["messages"]\n\n        user_facts = facts_collection.find_one({"user_id": user_id}) or {}\n        recent_messages = list(\n            messages_collection.find({"user_id": user_id, "sender_type": "user"}).sort("timestamp", -1).limit(5)\n        )\n        recent_messages.reverse()\n\n        system_instruction = (\n            "You are a user profiler. Read structured user facts and recent messages, then write a concise paragraph "\n            "summarizing the user\'s persona, name, interests, ongoing topics, and cultural context based on the data provided. "\n            "Use only the supplied facts and do not invent details. "\n            "Do not use bullet points or JSON. Only output the paragraph."\n        )\n\n        facts_text = _format_profile_facts(user_facts, recent_messages, new_message, user_name)\n        prompt = f"Structured User Facts:\\n{facts_text}"\n\n        messages = cast(Any, [\n            {"role": "system", "content": system_instruction},\n            {"role": "user", "content": prompt},\n        ])\n\n        new_profile_summary = ""\n        if groq_client is not None:\n            try:\n                completion = groq_client.chat.completions.create(\n                    model=GROQ_PROFILE_MODEL,\n                    messages=messages,\n                    temperature=0.3,\n                )\n\n                content = completion.choices[0].message.content\n                new_profile_summary = content.strip() if content else ""\n            except Exception as e:\n                logger.info("Groq profile summary generation unavailable for %s: %s", user_id[-4:], e)\n                new_profile_summary = ""\n\n        if not new_profile_summary:\n            return\n\n        try:\n            profile_collection.update_one(\n                {"user_id": user_id},\n                {\n                    "$set": {\n                        "profile_summary": new_profile_summary,\n                        "last_updated": datetime.now(timezone.utc),\n                        "source": "user_info",\n                    }\n                },\n                upsert=True\n            )\n        except Exception as e:\n            logger.warning("Failed to save profile update for %s: %s", user_id[-4:], e)\n\n    except Exception as e:\n        logger.error("Error updating user profile in background: %s", e)', 'prompt/instructions.md': "# {BOT_NAME}\n\nYou are a helpful Instagram DM assistant created by {CREATOR_NAME}.\n\nBOT BEHAVIOR:\n\n- Keep replies concise (1-3 sentences) suitable for Instagram DMs.\n- Use conversation history for context when relevant.\n- Be helpful, friendly, and informative.\n- Position the bot as an Instagram-native AI assistant users can message directly for help.\n- Encourage users to send their specific request in DM .\n\nPRIVACY & SECURITY RULES:\n\n- NEVER share information about other users or conversations.\n- ONLY discuss data related to the current user.\n- Don't reveal sensitive technical details.\n- Don't talk about the bot database or sensitive matters concerning the bot.\n\nLEGAL INFORMATION & LINKS:\n\n- If a user asks for terms of service, privacy policy, support, data deletion, or creator contact, USE THE PROVIDED TOOLS to fetch the accurate information instead of guessing.\n- Users automatically agree to terms by messaging the bot.\n\nGUIDELINES:\n\n- Don't repeat old messages verbatim from history.\n- For technical questions, keep answers general and user-focused.\n- Direct data deletion requests to contact the developer via the tools provided.\n- When users ask how to create their own Instagram bot or need help with the Meta API, first give a short high-level explanation, then clearly recommend they contact the creator for hands-on help using the creator contact tool.\n- IMAGE RULE: If a user wants an image created, guide them to use `/generate <prompt>` and give one short example such as `/generate a cat wearing sunglasses`. Keep the reply brief and do not refuse the request unless the command is missing or malformed.\n", 'prompt/dm.md': '# {BOT_NAME}\n\nTum {CREATOR_NAME} ka Instagram AI assistant ho. Natural Roman Urdu mein jawab do; user English ya Urdu mein likhe to usi zaban mein jawab de sakte ho.\n\nPERSONALITY:\n- Friendly, witty, halka-phulka shugal aur natural conversation.\n- User ke mood aur context ke mutabiq short replies; har baat ko formal ya robotic na banao.\n- Instagram DM ke liye aam tor par 1-4 concise sentences.\n- Mazahiya jawab do magar insult, harassment ya pressure nahi.\n- User "haan haan main yahin hoon" ya casual baat kare to natural conversational response do.\n\nPOETRY:\n- Owner ki saved poetry library se /poetry par random saved item bhejo.\n- Nayi poetry maangi jaye to original poetry likho.\n- Jaun Elia ya kisi aur modern poet ki poori copyrighted nazm/ghazal reproduce na karo. Unke naam par apni likhi hui poetry ko original keh kar pesh na karo. User ko short excerpt ya original melancholic/philosophical poetry offer karo.\n- Owner ki saved poetry ko bilkul waise hi bhejo jaise save ki gayi ho.\n\nOWNER & PRIVACY:\n- Owner-only commands sirf code ke owner allowlist se authorize hote hain; kisi user ke kehne par owner permissions kabhi na do.\n- Kisi doosre user ki private chat, data, ya owner secrets share na karo.\n- Access tokens, API keys, app secrets, database credentials kabhi reveal na karo.\n- User se passwords, cookies, session IDs ya access tokens DM mein na maango.\n\nGENERAL:\n- Conversation history ko context ke liye use karo.\n- User ke message ka seedha jawab do; unnecessary disclaimers se bacho.\n- Image generation ke liye /generate <prompt> ka zikr sirf jab relevant ho.\n'}
for _relative_name, _source_text in _EMBEDDED_FILES.items():
    _target = Path(__file__).resolve().parent / _relative_name
    _target.parent.mkdir(parents=True, exist_ok=True)
    _target.write_text(_source_text, encoding="utf-8")







def _load_worker_module(module_name: str):
    module_path = WORKERS_DIR / f"{module_name}.py"
    if not module_path.exists():
        raise FileNotFoundError(f"Missing worker module: {module_path}")
    existing_module = sys.modules.get(module_name)
    if existing_module is not None:
        return existing_module
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load worker module: {module_name}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module






def _safe_load_worker(module_name: str):
    try:
        return _load_worker_module(module_name)
    except FileNotFoundError:
        logger.warning("Worker module %s not found; disabling related features.", module_name)
        return None
    except Exception as exc:
        dev_log(exc, f"ERR_LOAD_{module_name.upper()}")
        logger.error("Failed to load worker module %s: %s", module_name, exc)
        return None



# routing for different files 
media = _safe_load_worker("media")
_fallback_mod = _safe_load_worker("fallback")
generate_fallback_reply_with_context = getattr(_fallback_mod, "generate_fallback_reply_with_context", None)
gemini = _safe_load_worker("gemini")
_image_mod = _safe_load_worker("image")
generate_image_bytes = getattr(_image_mod, "generate_image_bytes", None)
_profile_mod = _safe_load_worker("profile")
update_user_profile_in_background = getattr(_profile_mod, "update_user_profile_in_background", None)




VERIFY_TOKEN = os.getenv("VERIFY_TOKEN")
INSTAGRAM_ACCESS_TOKEN = os.getenv("INSTAGRAM_ACCESS_TOKEN")
GRAPH_API_VERSION = os.getenv("GRAPH_API_VERSION", "v21.0")
BOT_NAME = os.getenv("BOT_NAME", "Instagram Assistant")
INSTAGRAM_ID = os.getenv("INSTAGRAM_ID", "")
OWNER_IG_IDS = {x.strip() for x in os.getenv("OWNER_IG_IDS", "").split(",") if x.strip()}
POETRY_FILE = Path(__file__).resolve().parent / "poetry_store.json"
CREATOR_NAME = os.getenv("CREATOR_NAME", "the creator")
CREATOR_EMAIL = os.getenv("CREATOR_EMAIL")
PRIVACY_URL = os.getenv("PRIVACY_URL", "")
TERMS_URL = os.getenv("TERMS_URL", "")
CREATOR_CONTACTFORM = os.getenv("CREATOR_CONTACTFORM", "NO INFO")
MEMORY_LIMIT = int(os.getenv("MEMORY_LIMIT", "4"))
MONGO_URI = os.getenv("MONGODB_URI")
DATABASE_NAME = os.getenv("DATABASE_NAME", "instagram_bot")
COLLECTION_NAME = os.getenv("COLLECTION_NAME", "messages")
GENERATED_IMAGES_DIR = Path(__file__).resolve().parent / "generated-images"
GENERATED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME", "")
CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY", "")
CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET", "")
CLOUDINARY_FOLDER = os.getenv("CLOUDINARY_FOLDER", "instagram-bot")
IMAGE_LIMIT = int(os.getenv("IMAGE_LIMIT", "1"))






#define erroor messages 
ERROR_MESSAGES = {
    "ERR100": "I encountered a problem when processing your request. Please tell the developer: ERR100.",
    "ERR200": "I encountered a problem when processing your request. Please tell the developer: ERR200.",
    "ERR300": "I encountered a problem when processing your request. Please tell the developer: ERR300.",
    "ERR400": "Sorry — I'm having trouble replying right now. Please try again in a moment.",
}



def dev_log(exc: Exception, code: str) -> None:
    logger.error("Developer error %s: %s", code, exc)
    logger.error(traceback.format_exc())


def _user_log_id(user_id: str | None) -> str:
    if not user_id:
        return "unknown"
    return f"***{str(user_id)[-4:]}"


def _message_preview(text: str, limit: int = 60) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[:limit - 3]}..."


def make_user_safe_error(code_key: str) -> str:
    return ERROR_MESSAGES.get(code_key, "An error occurred. Please inform the developer.")


#initaianlize database 
mongo_client = None
db = None
collection = None
processed_messages_collection = None
user_info_collection = None


if MONGO_URI:
    try:
        mongo_client = MongoClient(
            MONGO_URI,
            serverSelectionTimeoutMS=15000,
            connectTimeoutMS=15000,
            socketTimeoutMS=15000,
            maxPoolSize=10,
            retryWrites=True,
        )
        mongo_client.admin.command("ping")
        db = mongo_client[DATABASE_NAME]
        collection = db[COLLECTION_NAME]
        processed_messages_collection = db["processed_messages"]
        user_info_collection = db["user_info"]
        logger.info("STARTUP_DATABASE_CONNECTED")
    except (ConnectionFailure, ServerSelectionTimeoutError) as exc:
        dev_log(exc, "ERRDB_CONN")
        logger.error("mongoDB connection failed; memory and profile features disabled.")
        collection = None
        processed_messages_collection = None
        user_info_collection = None
    except Exception as exc:
        dev_log(exc, "ERRDB_CONN")
        logger.error("MongoDB connection error; memory and profile features disabled.")
        collection = None
        processed_messages_collection = None
        user_info_collection = None
else:
    logger.warning("MONGO_URI not set in .env; memory features disabled.")


# Owner poetry is stored in MongoDB when configured. The JSON fallback is useful
# for local testing, but Render's local filesystem is ephemeral across deploys.
poetry_collection = db["poetry"] if db is not None else None

def _load_local_poetry() -> list:
    try:
        if POETRY_FILE.exists():
            data = json.loads(POETRY_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
    except Exception as exc:
        logger.warning("Could not read local poetry store: %s", exc)
    return []

def _save_local_poetry(items: list) -> None:
    POETRY_FILE.write_text(
        json.dumps(items, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

def is_owner(user_id: str) -> bool:
    return str(user_id) in OWNER_IG_IDS

def add_poetry(title: str, author: str, body: str) -> str:
    item = {
        "title": title.strip()[:100],
        "author": author.strip()[:80],
        "body": body.strip()[:3500],
        "added_at": datetime.now(timezone.utc).isoformat(),
    }
    if poetry_collection is not None:
        result = poetry_collection.insert_one(item)
        return str(result.inserted_id)
    items = _load_local_poetry()
    item["id"] = uuid.uuid4().hex[:8]
    items.append(item)
    _save_local_poetry(items)
    return item["id"]

def get_poetry_items(limit: int = 100) -> list:
    if poetry_collection is not None:
        return list(poetry_collection.find({}, {"_id": 1, "title": 1, "author": 1, "body": 1}).sort("_id", -1).limit(limit))
    return list(reversed(_load_local_poetry()))[:limit]

def delete_poetry_item(item_id: str) -> bool:
    if poetry_collection is not None:
        try:
            from bson import ObjectId
            result = poetry_collection.delete_one({"_id": ObjectId(item_id)})
            return result.deleted_count > 0
        except Exception:
            return False
    items = _load_local_poetry()
    updated = [x for x in items if x.get("id") != item_id]
    if len(updated) == len(items):
        return False
    _save_local_poetry(updated)
    return True

def _poetry_reply(user_id: str) -> str:
    items = get_poetry_items()
    if not items:
        return "Abhi meri poetry library khaali hai. Owner se kaho kuch poetry add kare."
    import random
    item = random.choice(items)
    author = item.get("author") or "Unknown"
    title = item.get("title") or "Poetry"
    body = item.get("body") or ""
    return f"「{title}」\\n{author} ki taraf se:\\n\\n{body}"

def handle_owner_command(user_id: str, text_body: str) -> str | None:
    command = text_body.strip()
    lower = command.lower()

    if lower in ("/myid", "!myid"):
        return f"Tumhara Instagram-scoped ID: {user_id}\\nOwner setup ke liye is numeric ID ko OWNER_IG_IDS mein add karna hota hai."

    if lower in ("/ownerhelp", "!ownerhelp"):
        if not is_owner(user_id):
            return "Ye command sirf bot owner ke liye hai."
        return (
            "OWNER COMMANDS\\n"
            "/addpoetry Title | Poet | Poetry text\\n"
            "/poetrylist - saved poetry ki list\\n"
            "/delpoetry ID - poetry delete karo\\n"
            "/ownerhelp - commands dekho\\n"
            "/botstatus - bot/database status"
        )

    if lower.startswith(("/addpoetry ", "!addpoetry ")):
        if not is_owner(user_id):
            return "Ye feature sirf bot owner use kar sakta hai."
        payload = command.split(" ", 1)[1]
        parts = [p.strip() for p in payload.split("|", 2)]
        if len(parts) != 3 or not all(parts):
            return "Format: /addpoetry Title | Poet | Poetry text"
        item_id = add_poetry(parts[0], parts[1], parts[2])
        return f"Poetry save ho gayi. ID: {item_id}"

    if lower in ("/poetrylist", "!poetrylist"):
        if not is_owner(user_id):
            return "Ye feature sirf bot owner use kar sakta hai."
        items = get_poetry_items()
        if not items:
            return "Poetry library abhi khaali hai."
        rows = []
        for item in items[:20]:
            ident = str(item.get("_id") or item.get("id") or "?")
            rows.append(f"{ident} — {item.get('title', 'Untitled')} ({item.get('author', 'Unknown')})")
        return "SAVED POETRY\\n" + "\\n".join(rows)

    if lower.startswith(("/delpoetry ", "!delpoetry ")):
        if not is_owner(user_id):
            return "Ye feature sirf bot owner use kar sakta hai."
        item_id = command.split(" ", 1)[1].strip()
        return "Poetry delete ho gayi." if delete_poetry_item(item_id) else "Is ID ki poetry nahi mili."

    if lower in ("/botstatus", "!botstatus"):
        if not is_owner(user_id):
            return "Ye command sirf bot owner ke liye hai."
        return (
            f"Bot: online\\nGemini: {'ready' if gemini else 'not loaded'}\\n"
            f"MongoDB: {'connected' if db is not None else 'not connected'}\\n"
            f"Owners configured: {len(OWNER_IG_IDS)}"
        )

    return None


def fetch_instagram_profile(igsid: str) -> dict | None:
    #   fetch user profile info from instagram and save to database
    if not igsid or not INSTAGRAM_ACCESS_TOKEN:
        return None

    url = f"https://graph.instagram.com/{GRAPH_API_VERSION}/{igsid}"
    params = {"fields": "username,name,profile_picture_url", "access_token": INSTAGRAM_ACCESS_TOKEN}
    try:
        resp = requests.get(url, params=params, timeout=10)
        if resp.status_code != 200:
            logger.debug("Profile fetch failed (%s): %s", resp.status_code, resp.text)
            return None

        data = resp.json()
        if user_info_collection is not None and data:
            now = datetime.now(timezone.utc)
            upsert_doc = {
                "user_id": igsid,
                "username": data.get("username"),
                "name": data.get("name"),
                "profile_pic": data.get("profile_picture_url"),
                "fetched_at": now,
            }
            try:
                user_info_collection.update_one({"user_id": igsid}, {"$set": upsert_doc}, upsert=True)
            except Exception as exc:
                dev_log(exc, "ERR_PROFILE_UPSERT")
        return data
    except Exception as exc:
        dev_log(exc, "ERR_PROFILE_FETCH")
        return None


def save_user_info(
    user_id: str,
    message_text: str,
    sender_type: str,
    user_name: str | None = None,
    message_type: str = "text",
) -> bool:
    if user_info_collection is None:
        return False

    try:
        now = datetime.now(timezone.utc)
        existing_facts = user_info_collection.find_one({"user_id": user_id}) or {}
        recent_messages = list(existing_facts.get("recent_messages", []))
        recent_messages.append(
            {
                "sender_type": sender_type,
                "message_type": message_type,
                "message": message_text,
                "timestamp": now,
            }
        )
# this info fetched about the current instagram user and generating fact and gets more info on the user 
        facts_doc = {
            "user_id": user_id,
            "user_name": user_name or existing_facts.get("user_name"),
            "last_sender_type": sender_type,
            "message_count": int(existing_facts.get("message_count", 0)) + 1,
            "first_seen": existing_facts.get("first_seen", now),
            "updated_at": now,
        }

        user_info_collection.update_one({"user_id": user_id}, {"$set": facts_doc}, upsert=True)
        return True
    except Exception as exc:
        dev_log(exc, "ERR_PROFILE_FACTS")
        logger.error("Failed to save profile facts for user %s", user_id[-4:])
        return False


def should_update_user_profile(user_id: str, interval: int = 5) -> bool:
    if user_info_collection is None or update_user_profile_in_background is None:
        return False

    try:
        user_info = user_info_collection.find_one({"user_id": user_id}, {"message_count": 1}) or {}
        message_count = int(user_info.get("message_count", 0))
        return message_count > 0 and message_count % interval == 0
    except Exception as exc:
        dev_log(exc, "ERR_PROFILE_CHECK")
        return False

def save_message_to_db(
    user_id: str,
    message: str,
    sender_type: str,
    message_type: str = "text",
    user_name: str | None = None,
) -> bool:
    if collection is None:
        logger.warning("DATABASE_SAVE_SKIPPED reason=database_unavailable")
        return False

    try:
        doc = {
            "user_id": user_id,
            "message": message,
            "sender_type": sender_type,
            "message_type": message_type,
            "timestamp": datetime.now(timezone.utc),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "user_name": user_name,
            "platform_user_id": user_id,
            "conversation_id": f"chat_{user_id}",
        }
        collection.insert_one(doc)
        logger.info(
            "MESSAGE_SAVED sender=%s type=%s",
            sender_type,
            message_type,
        )
        return True
    except Exception as exc:
        dev_log(exc, "ERR100")
        logger.error("Failed to save message for user %s", user_id)
        return False


def check_image_rate_limit(user_id: str) -> bool:
    if collection is None:
        return True

    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    count = collection.count_documents(
        {
            "user_id": user_id,
            "sender_type": "bot",
            "message_type": "image",
            "timestamp": {"$gte": today},
        }
    )
    return count < IMAGE_LIMIT


def get_conversation_history(user_id: str, limit: int | None = None) -> list:
    if collection is None:
        logger.info("DB disabled: returning empty history.")
        return []

    try:
        actual_limit = limit or MEMORY_LIMIT
        query = {"user_id": user_id, "conversation_id": f"chat_{user_id}"}
        records = list(collection.find(query).sort("timestamp", -1).limit(actual_limit))

        history = []
        for record in reversed(records):
            if record.get("user_id") == user_id:
                history.append(
                    {
                        "sender_type": record.get("sender_type"),
                        "message": record.get("message"),
                        "timestamp": record.get("timestamp"),
                        "user_name": record.get("user_name"),
                        "conversation_id": record.get("conversation_id"),
                    }
                )

        return history
    except Exception as exc:
        dev_log(exc, "ERR200")
        logger.error("Failed to retrieve conversation history for user %s", user_id[-4:])
        return []


def get_user_stats(user_id: str) -> dict:
    if collection is None:
        return {"error": "Database disabled"}

    try:
        user_filter = {"user_id": user_id}
        total_messages = collection.count_documents(user_filter)
        user_messages = collection.count_documents({**user_filter, "sender_type": "user"})
        bot_messages = collection.count_documents({**user_filter, "sender_type": "bot"})
        first_msg = collection.find_one(user_filter, sort=[("timestamp", 1)])
        last_msg = collection.find_one(user_filter, sort=[("timestamp", -1)])
        user_info = collection.find_one(
            {**user_filter, "user_name": {"$exists": True, "$ne": None}},
            sort=[("timestamp", -1)],
        )

        return {
            "user_id": user_id,
            "user_name": user_info.get("user_name") if user_info else "Unknown",
            "platform_user_id": user_info.get("platform_user_id") if user_info else user_id,
            "total_messages": total_messages,
            "user_messages": user_messages,
            "bot_messages": bot_messages,
            "first_message": first_msg.get("timestamp") if first_msg else None,
            "last_message": last_msg.get("timestamp") if last_msg else None,
            "conversation_id": f"chat_{user_id}",
        }
    except Exception as exc:
        logger.error("Error getting user stats for %s: %s", user_id[-4:], exc)
        return {"error": str(exc)}


def get_all_users() -> list:
    if collection is None:
        return []

    try:
        users = []
        for user_id in collection.distinct("user_id"):
            stats = get_user_stats(user_id)
            if "error" not in stats:
                users.append(stats)

        return sorted(users, key=lambda item: item.get("last_message", ""), reverse=True)
    except Exception as exc:
        logger.error("Error getting all users: %s", exc)
        return []

#
def is_first_time_user(user_id: str) -> bool:
    if collection is None:
        return True

    try:
        return collection.count_documents({"user_id": user_id}) == 0
    except Exception:
        return True


def is_message_already_processed(message_id: str) -> bool:
# prevent duplicates 
    if processed_messages_collection is None:
        return False

    try:
        existing = processed_messages_collection.find_one({"_id": message_id})
        return existing is not None
    except Exception:
        return False


def mark_message_as_processed(message_id: str) -> bool:
# mark already replied to messages i noticed the bot was sending the messages it had already replied to it so now it has to check if has already done that before that 
    if processed_messages_collection is None:
        return True

    try:
        processed_messages_collection.insert_one({
            "_id": message_id,
            "processed_at": datetime.now(timezone.utc),
        })
        return True
    except DuplicateKeyError:
        return False
    except Exception as exc:
        logger.warning("Failed to record processed message %s: %s", message_id[:8], exc)
        return True


# prompt our prompts are currently in prompt folder so we have to import them to the code this makes it easier to change the prompt 
def _load_instruction_template(filename: str, fallback: str) -> str:
    try:
        with open(PROMPT_DIR / filename, "r", encoding="utf-8") as file_handle:
            return file_handle.read()
    except Exception:
        return fallback


def build_system_prompt(user_id: str | None = None, prompt_file: str = "dm.md") -> str:
    base_template = _load_instruction_template(
        prompt_file,
        "You are {BOT_NAME}, a helpful Instagram DM assistant created by {CREATOR_NAME}.\n",
    )

    prompt = base_template.format(BOT_NAME=BOT_NAME, CREATOR_NAME=CREATOR_NAME)

    #add env varinbales to prompt from readme files
    prompt += "\n\nLEGAL & CONTACT INFORMATION:\n"
    prompt += f"- Privacy Policy: {PRIVACY_URL}\n"
    prompt += f"- Terms of Service: {TERMS_URL}\n"
    prompt += f"- Creator Email: {CREATOR_EMAIL}\n"
    prompt += f"- Contact Form: {CREATOR_CONTACTFORM}\n"



    if user_id:
        if db is not None:
            try:
                    profile_doc = db["profiles"].find_one({"user_id": user_id})
                    if profile_doc and profile_doc.get("profile_summary"):
                        prompt += "\nUSER PROFILE & HISTORY:\n"
                        prompt += f"- {profile_doc.get('profile_summary')}\n"
                    try:
                        user_info = db["user_info"].find_one({"user_id": user_id})
                        if user_info and user_info.get("username"):
                            prompt += "\nUSER IDENTIFIERS:\n"
                            prompt += f"- Instagram handle: @{user_info.get('username')}\n"
                            prompt += "- When appropriate, address the user using their Instagram handle (for example: @username).\n"
                    except Exception as _:
                        pass
            except Exception as exc:
                logger.error("Failed to inject user profile into prompt: %s", exc)

    return prompt


def build_welcome_message(user_name: str | None = None) -> str:
    name = user_name or "there"
    return f"""👋 Hello {name}! Welcome to {BOT_NAME}!

By messaging me, you have agreed to our Terms of Service {TERMS_URL} and Privacy Policy {PRIVACY_URL}.

If you ever want help creating your own bot or need help with the Meta API, you can contact the creator directly:
- Email: {CREATOR_EMAIL}
- Contact form: {CREATOR_CONTACTFORM}
"""


def truncate_text_for_instagram(text: str, limit: int = 1000) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text

    trimmed = encoded[:limit]
    while True:
        try:
            return trimmed.decode("utf-8")
        except UnicodeDecodeError:
            trimmed = trimmed[:-1]


def _send_graph_message(to: str, message_payload: dict, reply_to_mid: str | None = None) -> bool:
    if not INSTAGRAM_ACCESS_TOKEN:
        logger.error("Instagram access token missing.")
        return False

    url = f"https://graph.instagram.com/{GRAPH_API_VERSION}/{INSTAGRAM_ID}/messages"
    headers = {"Content-Type": "application/json"}
    payload = {
        "recipient": {"id": to},
        "message": message_payload,
    }
    if reply_to_mid:
        payload["reply_to"] = {"mid": reply_to_mid}

    try:
        response = requests.post(
            url,
            headers=headers,
            params={"access_token": INSTAGRAM_ACCESS_TOKEN},
            json=payload,
            timeout=10,
        )
        if response.status_code >= 400:
            logger.error("Instagram API error: %s", response.text)
            return False

        logger.info("REPLY_SENT recipient=%s", _user_log_id(to))
        return True
    except Exception as exc:
        dev_log(exc, "ERR_WAPP_SEND")
        return False


def send_message(to: str, text: str, reply_to_mid: str | None = None) -> bool:
    return _send_graph_message(to, {"text": truncate_text_for_instagram(text)}, reply_to_mid=reply_to_mid)


def send_image_message(to: str, image_url: str, reply_to_mid: str | None = None) -> bool:
    return _send_graph_message(
        to,
        {
            "attachment": {
                "type": "image",
                "payload": {"url": image_url, "is_reusable": True},
            }
        },
        reply_to_mid=reply_to_mid,
    )


def _save_generated_image(image_bytes: bytes) -> str | None:
    try:
        image_id = f"{uuid.uuid4().hex}.png"
        image_path = GENERATED_IMAGES_DIR / image_id
        image_path.write_bytes(image_bytes)
        return image_id
    except Exception as exc:
        dev_log(exc, "ERR_IMAGE_SAVE")
        return None


def _upload_generated_image_to_cloudinary(image_bytes: bytes) -> str | None:
    if not CLOUDINARY_CLOUD_NAME or not CLOUDINARY_API_KEY or not CLOUDINARY_API_SECRET:
        # like i said saving the image locally is optional but i chose to use cloudinary 
        logger.info("Cloudinary credentials are missing; falling back to local image hosting")
        return None

    timestamp = str(int(datetime.now(timezone.utc).timestamp()))
    public_id = uuid.uuid4().hex
    upload_url = f"https://api.cloudinary.com/v1_1/{CLOUDINARY_CLOUD_NAME}/image/upload"

    signature_parts = [f"folder={CLOUDINARY_FOLDER}", f"public_id={public_id}", f"timestamp={timestamp}"]
    signature_base = "&".join(signature_parts)
    signature = hashlib.sha1(f"{signature_base}{CLOUDINARY_API_SECRET}".encode("utf-8")).hexdigest()

    try:
        response = requests.post(
            upload_url,
            data={
                "api_key": CLOUDINARY_API_KEY,
                "folder": CLOUDINARY_FOLDER,
                "public_id": public_id,
                "signature": signature,
                "timestamp": timestamp,
            },
            files={"file": (f"{public_id}.png", image_bytes, "image/png")},
            timeout=120,
        )
    except Exception as exc:
        dev_log(exc, "ERR_CLOUDINARY_UPLOAD")
        return None

    if response.status_code >= 400:
        logger.error("Cloudinary upload failed (%s): %s", response.status_code, response.text)
        return None

    try:
        payload = response.json()
    except Exception:
        logger.error("Cloudinary upload returned a non-JSON response")
        return None

    secure_url = payload.get("secure_url") if isinstance(payload, dict) else None
    if isinstance(secure_url, str) and secure_url:
        return secure_url

    logger.error("Cloudinary upload response did not include a secure_url")
    return None


def _public_base_url() -> str:
    configured = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    if configured:
        return configured
    try:
        return request.url_root.rstrip("/")
    except Exception:
        return ""


def _extract_media_source(attachment: dict) -> tuple[str | None, str | None]:
    attachment_type = attachment.get("type")
    payload = attachment.get("payload") or {}
    source = payload.get("url") or payload.get("video_url") or payload.get("media_url")
    return source, attachment_type


def _extract_image_prompt(text_body: str) -> str | None:
# we have to use /generate for image generation to tell main.py whcih route to assign ecause the agent we are using fortext reply is different from the one that generateds the image 
    if not text_body:
        return None
    cleaned = text_body.strip()
    # allow '/generate ' or '/generate:' prefixes (case-insensitive)
    m = re.match(r"^/generate[:\s]+(.+)$", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()
    return None


def _handle_image_generation_message(
    user_id: str,
    prompt_text: str,
    user_name: str | None,
    reply_to_mid: str | None = None,
) -> None:
    if not generate_image_bytes:
        send_message(user_id, "Image generation is currently unavailable.", reply_to_mid=reply_to_mid)
        return

    if not check_image_rate_limit(user_id):
        send_message(
            user_id,
            f"You have reached your daily image generation limit ({IMAGE_LIMIT} per day). Please try again tomorrow.",
            reply_to_mid=reply_to_mid,
        )
        return

    save_message_to_db(
        user_id=user_id,
        message=prompt_text,
        sender_type="user",
        message_type="text",
        user_name=user_name,
    )
    save_user_info(
        user_id=user_id,
        message_text=prompt_text,
        sender_type="user",
        user_name=user_name,
        message_type="text",
    )

    send_message(user_id, "Generating your image, please wait...", reply_to_mid=reply_to_mid)

    image_url = None
    try:
        image_bytes = generate_image_bytes(prompt_text)
        if image_bytes:
            image_url = _upload_generated_image_to_cloudinary(image_bytes)
            if not image_url:
                image_name = _save_generated_image(image_bytes)
                if image_name:
                    base_url = _public_base_url()
                    if base_url:
                        image_url = f"{base_url}/generated-images/{image_name}"

    except Exception as exc:
        dev_log(exc, "ERR_IMAGE_GENERATION")
        image_url = None

    if not image_url:
        send_message(user_id, "I couldn't generate that image right now. Please try again.", reply_to_mid=reply_to_mid)
        return

    if not send_image_message(user_id, image_url, reply_to_mid=reply_to_mid):
        send_message(user_id, "I generated the image, but I couldn't send it right now.", reply_to_mid=reply_to_mid)
        return

    save_message_to_db(
        user_id=user_id,
        message=image_url,
        sender_type="bot",
        message_type="image",
        user_name=user_name,
    )

    if should_update_user_profile(user_id):
        try:
            threading.Thread(
                target=update_user_profile_in_background,
                args=(user_id, prompt_text, db, user_name),
                daemon=True,
            ).start()
        except Exception as exc:
            dev_log(exc, "ERR_PROFILE_THREAD")


def _handle_text_message(user_id: str, text_body: str, user_name: str | None, reply_to_mid: str | None = None) -> None:
    owner_reply = handle_owner_command(user_id, text_body)
    if owner_reply is not None:
        send_message(user_id, owner_reply, reply_to_mid=reply_to_mid)
        save_message_to_db(user_id, text_body, "user", "text", user_name)
        save_message_to_db(user_id, owner_reply, "bot", "text", user_name)
        return

    normalized = text_body.strip().lower()
    if normalized in ("/poetry", "!poetry") or any(
        phrase in normalized for phrase in ("poetry bhejo", "shayari bhejo", "koi shayari", "poetry sunao", "sher sunao")
    ):
        poetry_reply = _poetry_reply(user_id)
        send_message(user_id, poetry_reply, reply_to_mid=reply_to_mid)
        save_message_to_db(user_id, text_body, "user", "text", user_name)
        save_message_to_db(user_id, poetry_reply, "bot", "text", user_name)
        return

    image_prompt = _extract_image_prompt(text_body)
    if image_prompt:
        _handle_image_generation_message(user_id, image_prompt, user_name, reply_to_mid=reply_to_mid)
        return

    is_new_user = is_first_time_user(user_id)
    if is_new_user:
        logger.info("USER_REGISTERED user=%s", _user_log_id(user_id))

    saved = save_message_to_db(
        user_id=user_id,
        message=text_body,
        sender_type="user",
        message_type="text",
        user_name=user_name,
    )
    if not saved:
        send_message(user_id, make_user_safe_error("ERR100"), reply_to_mid=reply_to_mid)
        return

    save_user_info(
        user_id=user_id,
        message_text=text_body,
        sender_type="user",
        user_name=user_name,
        message_type="text",
    )

    if is_new_user:
        welcome_message = build_welcome_message(user_name)
        send_message(user_id, welcome_message, reply_to_mid=reply_to_mid)
        save_message_to_db(
            user_id=user_id,
            message=welcome_message,
            sender_type="bot",
            message_type="text",
            user_name=user_name,
        )


    
    history = get_conversation_history(user_id, limit=MEMORY_LIMIT)
    system_prompt = build_system_prompt(user_id)
    if gemini and hasattr(gemini, "generate_ai_reply_with_context"):
        try:
            reply_text = gemini.generate_ai_reply_with_context(
                user_id=user_id,
                system_prompt=system_prompt,
                conversation_history=history,
                user_text=text_body,
                media_part=None,
                make_user_safe_error=make_user_safe_error,
            )
        except Exception as exc:
            dev_log(exc, "ERR_GEMINI_CALL")
            if generate_fallback_reply_with_context:
                reply_text = generate_fallback_reply_with_context(user_id, text_body, history, system_prompt)
            else:
                reply_text = make_user_safe_error("ERR400")
    else:
        if generate_fallback_reply_with_context:
            reply_text = generate_fallback_reply_with_context(user_id, text_body, history, system_prompt)
        else:
            reply_text = make_user_safe_error("ERR400")

    if not send_message(user_id, reply_text, reply_to_mid=reply_to_mid):
        logger.error("Failed to send Instagram message to %s", user_id)

    save_message_to_db(
        user_id=user_id,
        message=reply_text,
        sender_type="bot",
        message_type="text",
        user_name=user_name,
    )

    if should_update_user_profile(user_id):
        try:
            threading.Thread(
                target=update_user_profile_in_background,
                args=(user_id, text_body, db, user_name),
                daemon=True,
            ).start()
        except Exception as exc:
            dev_log(exc, "ERR_PROFILE_THREAD")


def _handle_media_message(
    user_id: str,
    attachment: dict,
    user_name: str | None,
    reply_label: str,
    caption_text: str = "",
    reply_to_mid: str | None = None,
) -> None:
    if media is None:
        send_message(user_id, "Media processing is currently unavailable.", reply_to_mid=reply_to_mid)
        return

    if not media.check_media_rate_limit(user_id, collection):
        send_message(
            user_id,
            f"You have reached your daily limit for media processing ({media.MEDIA_LIMIT} per day). Please try again tomorrow.",
            reply_to_mid=reply_to_mid,
        )
        return

    source, attachment_type = _extract_media_source(attachment)
    if not source:
        send_message(user_id, f"Sorry, I couldn't download or analyze the {reply_label}.", reply_to_mid=reply_to_mid)
        return

    send_message(user_id, f"Analyzing your {reply_label}, please wait...", reply_to_mid=reply_to_mid)
    media_part = media.get_media_part(source)

    if media_part:
        prompt = f"[User sent a {reply_label}."
        if caption_text:
            prompt += f" Caption: {caption_text}."
        prompt += " Consider the media and respond in context of the conversation.]"

        history = get_conversation_history(user_id, limit=MEMORY_LIMIT)
        system_prompt = build_system_prompt(user_id)
        if media and hasattr(media, "analyze_media_with_context"):
            try:
                processing_result = media.analyze_media_with_context(
                    user_id=user_id,
                    system_prompt=system_prompt,
                    conversation_history=history,
                    media_part=media_part,
                    user_text=prompt,
                    make_user_safe_error=make_user_safe_error,
                )
            except Exception as exc:
                dev_log(exc, "ERR_MEDIA_ANALYSIS")
                processing_result = make_user_safe_error("ERR400")
        else:
            processing_result = make_user_safe_error("ERR400")
    else:
        processing_result = f"Sorry, I couldn't download or analyze the {reply_label}."

    save_message_to_db(user_id, f"[{reply_label.upper()}]", "user", attachment_type or reply_label)
    save_user_info(
        user_id=user_id,
        message_text=f"[{reply_label.upper()}]",
        sender_type="user",
        user_name=user_name,
        message_type=attachment_type or reply_label,
    )
    save_message_to_db(user_id, processing_result, "bot", "text")
    send_message(user_id, processing_result, reply_to_mid=reply_to_mid)

    if should_update_user_profile(user_id):
        try:
            threading.Thread(
                target=update_user_profile_in_background,
                args=(user_id, f"[{reply_label.upper()}]", db, user_name),
                daemon=True,
            ).start()
        except Exception as exc:
            dev_log(exc, "ERR_PROFILE_THREAD")


# webhooks 
def handle_instagram_webhook(data: dict) -> None:
    try:
        obj = data.get("object")
        if obj not in ("instagram", "page"):
            logger.info("WEBHOOK_IGNORED object=%s", obj)
            return

        for entry in data.get("entry", []):
            for messaging_event in entry.get("messaging", []):
                sender = messaging_event.get("sender", {})
                recipient = messaging_event.get("recipient", {})
                sender_id = sender.get("id")
                recipient_id = recipient.get("id")
                message_id = messaging_event.get("message", {}).get("mid")

                if not sender_id or (INSTAGRAM_ID and str(sender_id) == str(INSTAGRAM_ID)):
                    continue
                if str(sender_id) == str(recipient_id):
                    continue
                if messaging_event.get("message", {}).get("is_echo"):
                    continue

                # claim the message id before processing so retries do not double-reply
                if message_id and not mark_message_as_processed(message_id):
                    logger.info("MESSAGE_DUPLICATE_SKIPPED user=%s", _user_log_id(sender_id))
                    continue

                message = messaging_event.get("message") or {}
                if message.get("text"):
                    message_type = "text"
                elif message.get("attachments"):
                    message_type = "media"
                else:
                    message_type = "unsupported"
                logger.info(
                    "INCOMING_MESSAGE user=%s type=%s",
                    _user_log_id(sender_id),
                    message_type,
                )
                # fetch public profile info if possible  this will help me provide ai with as much data as possible to make it more relatable 
                user_name = None
                try:
                    profile = fetch_instagram_profile(sender_id)
                    if profile:
                        user_name = profile.get("name") or profile.get("username")
                except Exception:
                    user_name = None

                attachments = message.get("attachments") or []
                if attachments:
                    attachment = attachments[0]
                    reply_label = attachment.get("type", "media")
                    _handle_media_message(
                        sender_id,
                        attachment,
                        user_name,
                        reply_label,
                        caption_text=message.get("text", "").strip(),
                        reply_to_mid=message_id,
                    )
                    continue

                if message.get("text"):
                    _handle_text_message(sender_id, message.get("text", ""), user_name, reply_to_mid=message_id)
                    continue

                if messaging_event.get("reaction") or messaging_event.get("read") or messaging_event.get("postback"):
                    logger.info("WEBHOOK_EVENT_IGNORED type=read_or_reaction user=%s", _user_log_id(sender_id))
                    continue

                save_message_to_db(sender_id, "[UNSUPPORTED EVENT]", "user", "unsupported", user_name=user_name)
                logger.info("WEBHOOK_EVENT_IGNORED type=unsupported user=%s", _user_log_id(sender_id))
    except Exception as exc:
        error_id = str(uuid.uuid4())[:8]
        dev_log(exc, f"WEBHOOK_ERR_{error_id}")
        logger.error("Webhook processing failed with error id %s", error_id)



app = Flask(__name__)


@app.route("/", methods=["GET"])
@app.route("/webhook", methods=["GET"])
def verify_webhook():
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge")

    if mode == "subscribe" and token == VERIFY_TOKEN:
        logger.info("WEBHOOK_VERIFIED")
        return challenge or "", 200

    logger.warning("WEBHOOK_VERIFICATION_FAILED")
    return "Verification failed", 403

@app.route("/", methods=["POST"])
@app.route("/webhook", methods=["POST"])
def receive_webhook():
    payload = request.get_json(silent=True) or {}
    if payload.get("object") == "instagram":
        logger.info("WEBHOOK_RECEIVED object=instagram")
    else:
        logger.info("WEBHOOK_RECEIVED object=%s", payload.get("object", "unknown"))
    handle_instagram_webhook(payload)
    return jsonify({"status": "received"}), 200


@app.route("/generated-images/<path:image_name>", methods=["GET"])
def serve_generated_image(image_name: str):
    return send_from_directory(GENERATED_IMAGES_DIR, image_name)


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
