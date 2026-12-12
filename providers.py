"""Model providers.

Adding a model needs no code: put an entry in models.json. Adding a new API
shape needs one class decorated with @provider("name").
"""
import asyncio
import json
import os
from typing import AsyncIterator

import httpx

REGISTRY: dict[str, type] = {}


def provider(name: str):
    def register(cls):
        REGISTRY[name] = cls
        return cls
    return register


def _openai_content(m):
    if not m.get("images"):
        return m["content"]
    parts = [{"type": "text", "text": m["content"]}]
    return parts + [{"type": "image_url", "image_url": {"url": u}} for u in m["images"]]


def _anthropic_content(m):
    if not m.get("images"):
        return m["content"]
    blocks = []
    for url in m["images"]:
        head, data = url.split(",", 1)
        blocks.append({"type": "image", "source": {
            "type": "base64", "media_type": head[5:].split(";")[0], "data": data}})
    return blocks + [{"type": "text", "text": m["content"]}]


class Provider:
    def __init__(self, cfg: dict):
        self.cfg = cfg

    def key(self) -> str:
        return os.environ.get(self.cfg.get("api_key_env", ""), "")

    async def stream(self, system: str, messages: list[dict], opts: dict) -> AsyncIterator[str]:
        raise NotImplementedError
        yield  # makes this an async generator


async def _lines(resp: httpx.Response):
    if resp.status_code >= 400:
        body = (await resp.aread()).decode(errors="replace")
        raise RuntimeError(f"{resp.status_code} from model API: {body[:300]}")
    async for line in resp.aiter_lines():
        if line.startswith("data: "):
            yield line[6:]


@provider("openai")
class OpenAICompatible(Provider):
    """OpenAI, Gemini (compat endpoint), OpenRouter, Together, vLLM... anything
    that speaks /chat/completions."""

    async def stream(self, system, messages, opts):
        body = {
            "model": self.cfg["model"],
            "stream": True,
            "temperature": opts["temperature"],
            "max_tokens": opts["max_tokens"],
            "messages": [{"role": "system", "content": system}, *[{"role": m["role"], "content": _openai_content(m)} for m in messages]],
        }
        url = self.cfg["base_url"].rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {self.key()}"}
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("POST", url, json=body, headers=headers) as resp:
                async for data in _lines(resp):
                    if data == "[DONE]":
                        return
                    choices = json.loads(data).get("choices") or [{}]
                    text = choices[0].get("delta", {}).get("content")
                    if text:
                        yield text


@provider("anthropic")
class Anthropic(Provider):
    async def stream(self, system, messages, opts):
        body = {
            "model": self.cfg["model"],
            "stream": True,
            "system": system,
            "temperature": opts["temperature"],
            "max_tokens": opts["max_tokens"],
            "messages": [{"role": m["role"], "content": _anthropic_content(m)} for m in messages],
        }
        url = self.cfg.get("base_url", "https://api.anthropic.com/v1").rstrip("/") + "/messages"
        headers = {"x-api-key": self.key(), "anthropic-version": "2023-06-01"}
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("POST", url, json=body, headers=headers) as resp:
                async for data in _lines(resp):
                    event = json.loads(data)
                    if event.get("type") == "content_block_delta":
                        text = event["delta"].get("text")
                        if text:
                            yield text


@provider("openai-image")
class OpenAIImage(Provider):
    """Any /images/generations endpoint. Mark the models.json entry with "kind": "image"."""

    async def generate(self, prompt: str) -> str:
        url = self.cfg["base_url"].rstrip("/") + "/images/generations"
        headers = {"Authorization": f"Bearer {self.key()}"}
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(url, json={"model": self.cfg["model"], "prompt": prompt, "n": 1}, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"{resp.status_code} from image API: {resp.text[:300]}")
        item = resp.json()["data"][0]
        return item.get("url") or "data:image/png;base64," + item["b64_json"]


@provider("gemini-image")
class GeminiImage(Provider):
    """Gemini image models use generateContent, not /images/generations. Needs billing enabled on the key."""

    async def generate(self, prompt: str) -> str:
        base = self.cfg.get("base_url", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}}
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(f"{base}/models/{self.cfg['model']}:generateContent", json=body,
                                     headers={"x-goog-api-key": self.key()})
        if resp.status_code >= 400:
            raise RuntimeError(f"{resp.status_code} from Gemini image API: {resp.text[:300]}")
        for candidate in resp.json().get("candidates", []):
            for part in candidate.get("content", {}).get("parts", []):
                blob = part.get("inlineData") or part.get("inline_data")
                if blob:
                    mime = blob.get("mimeType") or blob.get("mime_type") or "image/png"
                    return f"data:{mime};base64,{blob['data']}"
        raise RuntimeError("Gemini ने कोई इमेज नहीं लौटाई")


@provider("elevenlabs")
class ElevenLabs(Provider):
    """Text to speech. models.json needs "kind": "tts" and "voice_id"."""

    async def speak(self, text: str) -> bytes:
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self.cfg['voice_id']}"
        body = {"text": text, "model_id": self.cfg.get("model", "eleven_multilingual_v2")}
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(url, params={"output_format": "mp3_44100_128"}, headers={"xi-api-key": self.key()}, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(f"{resp.status_code} from ElevenLabs: {resp.text[:300]}")
        return resp.content


@provider("openai-tts")
class OpenAITTS(Provider):
    async def speak(self, text: str) -> bytes:
        url = self.cfg["base_url"].rstrip("/") + "/audio/speech"
        body = {"model": self.cfg["model"], "voice": self.cfg.get("voice", "alloy"), "input": text, "response_format": "mp3"}
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(url, json=body, headers={"Authorization": f"Bearer {self.key()}"})
        if resp.status_code >= 400:
            raise RuntimeError(f"{resp.status_code} from TTS API: {resp.text[:300]}")
        return resp.content


@provider("demo")
class Demo(Provider):
    """Works without any key, for testing the pipeline end to end."""

    async def stream(self, system, messages, opts):
        reply = f"डेमो मॉडल। आपने कहा: {messages[-1]['content']}"
        for word in reply.split(" "):
            await asyncio.sleep(0.04)
            yield word + " "


def load_models(path: str | None = None) -> dict[str, Provider]:
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "models.json")
    entries = [{"id": "demo", "label": "Demo (no key)", "provider": "demo"}]
    if os.path.exists(path):
        with open(path) as f:
            entries += json.load(f)
    # Skip entries switched off ("enabled": false) and templates still holding a PUT_... placeholder.
    entries = [e for e in entries if e.get("enabled", True) and not any(str(v).startswith("PUT_") for v in e.values())]
    return {e["id"]: REGISTRY[e["provider"]](e) for e in entries}
