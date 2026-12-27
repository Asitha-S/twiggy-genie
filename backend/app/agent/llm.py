"""One small adapter for any OpenAI-compatible chat API. Provider and model come from env vars."""

import asyncio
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
            timeout=60,
            transport=transport,
        )

    async def complete(self, messages: list[dict], tools: list[dict]) -> Reply:
        body = {"messages": messages, "temperature": 0}
        if tools:
            body["tools"] = tools
        problem = ""
        for attempt in range(self.tries):
            if attempt and problem != "switched model":
                await asyncio.sleep(2**attempt)
            try:
                response = await self.http.post(
                    "chat/completions", json=body | {"model": self.model}
                )
            except httpx.HTTPError as error:
                problem = type(error).__name__
                continue
            if response.status_code == 200:
                return self._read(response.json())
            problem = f"HTTP {response.status_code}"
            if response.status_code == 429 and self.backup and self.model != self.backup:
                # Free quotas are per model. Stay on the backup for the rest of this turn.
                self.model, problem = self.backup, "switched model"
                continue
            if response.status_code != 429 and response.status_code < 500:
                break  # trying again cannot fix a bad request or a bad key
        # Only the kind of problem. The full error text can contain the API key.
        logger.warning("Model call failed: %s", problem)
        raise LLMError(problem)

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
