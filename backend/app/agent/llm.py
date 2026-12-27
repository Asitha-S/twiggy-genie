"""One small adapter for any OpenAI-compatible chat API. Provider and model come from env vars."""

import asyncio
import json
import logging
from dataclasses import dataclass

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    pass


@dataclass
class Reply:
    message: dict  # {"role": "assistant", "content": ..., "tool_calls": [...]}
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None  # only when the provider reports it


class ChatLLM:
    def __init__(self, transport=None, tries: int = 3, use_backup: bool = True):
        self.model = settings.llm_model
        self.backup = settings.llm_backup_model if use_backup else ""
        self.tries = tries
        self.http = httpx.AsyncClient(
            base_url=settings.llm_base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            timeout=12,  # normal calls finish well within this, and a stalled call never answers
            transport=transport,
        )

    async def complete(self, messages: list[dict], tools: list[dict], on_text=None) -> Reply:
        """Ask the model. With on_text, stream: it gets each new piece of text, or None to start over."""
        body = {"messages": messages, "temperature": 0}
        if on_text:
            body |= {"stream": True, "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = tools
        problem = ""
        for attempt in range(self.tries):
            if attempt and self.backup and self.model != self.backup:
                # Free quotas are per model. Stay on the backup for the rest of this turn.
                self.model = self.backup
            elif attempt:
                await asyncio.sleep(2**attempt)
            if attempt and on_text:
                on_text(None)
            request = body | {"model": self.model}
            try:
                async with self.http.stream("POST", "chat/completions", json=request) as response:
                    if response.status_code == 200 and on_text:
                        return self._read(await self._collect(response, on_text))
                    if response.status_code == 200:
                        return self._read(json.loads(await response.aread()))
            except (httpx.HTTPError, ValueError) as error:
                problem = type(error).__name__
                continue
            problem = f"HTTP {response.status_code}"
            if response.status_code != 429 and response.status_code < 500:
                break  # trying again cannot fix a bad request or a bad key
        # Only the kind of problem. The full error text can contain the API key.
        logger.warning("Model call failed: %s", problem)
        raise LLMError(problem)

    @staticmethod
    async def _collect(response: httpx.Response, on_text) -> dict:
        """Put a streamed answer back together, in the shape of a normal one."""
        text, calls, usage = "", [], {}
        async for line in response.aiter_lines():
            if not line.startswith("data:") or line.endswith("[DONE]"):
                continue
            chunk = json.loads(line.removeprefix("data:"))
            usage = chunk.get("usage") or usage
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    text += delta["content"]
                    on_text(delta["content"])
                for part in delta.get("tool_calls") or []:
                    function = part.get("function") or {}
                    if function.get("name"):  # a name starts a new call, the rest are arguments
                        rest = {k: v for k, v in part.items() if k != "index"}
                        calls.append(
                            rest | {"function": {"name": function["name"], "arguments": ""}}
                        )
                    calls[-1]["function"]["arguments"] += function.get("arguments") or ""
        message = {"content": text, "tool_calls": calls}
        return {"choices": [{"message": message}], "usage": usage}

    @staticmethod
    def _read(data: dict) -> Reply:
        try:
            raw = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as error:
            raise LLMError("unexpected response") from error
        message = {"role": "assistant", "content": raw.get("content") or ""}
        if raw.get("tool_calls"):
            message["tool_calls"] = raw["tool_calls"]
        usage = data.get("usage") or {}
        return Reply(
            message,
            usage.get("prompt_tokens") or 0,
            usage.get("completion_tokens") or 0,
            usage.get("cost"),
        )

    async def aclose(self) -> None:
        await self.http.aclose()
