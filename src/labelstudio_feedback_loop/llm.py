"""Client for OpenAI-compatible chat-completion APIs."""

from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def normalize_content(content: Any) -> str:
    if not isinstance(content, str):
        raise RuntimeError("Record content must be text.")
    normalized = content.strip()
    while True:
        try:
            decoded = json.loads(normalized)
        except json.JSONDecodeError:
            break
        if isinstance(decoded, dict) and isinstance(decoded.get("content"), str):
            normalized = decoded["content"].strip()
        else:
            break
    if not normalized:
        raise RuntimeError("Record content cannot be empty.")
    return normalized


class OpenAICompatibleClient:
    """Apply reviewer feedback using any OpenAI-compatible chat endpoint."""

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        base_url = base_url.rstrip("/")
        if not base_url:
            raise ValueError("OPENAI_BASE_URL must not be empty.")
        if not model.strip():
            raise ValueError("OPENAI_MODEL must not be empty.")
        self.endpoint = (
            base_url
            if base_url.endswith("/chat/completions")
            else f"{base_url}/chat/completions"
        )
        self.api_key = api_key
        self.model = model

    def revise_content(
        self, title: str, content: str, feedback: list[dict[str, str]]
    ) -> str:
        request = Request(
            self.endpoint,
            data=json.dumps(
                {
                    "model": self.model,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Revise the supplied record using the reviewer feedback. "
                                "Preserve information not targeted by the feedback and do "
                                "not invent facts. Return only a JSON object with one "
                                "string field named 'content'."
                            ),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "title": title,
                                    "content": content,
                                    "feedback": [item["comment"] for item in feedback],
                                },
                                ensure_ascii=False,
                            ),
                        },
                    ],
                }
            ).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                body = response.read()
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"LLM endpoint returned HTTP {error.code} while revising a record: {detail}"
            ) from error
        except URLError as error:
            raise RuntimeError(
                f"Could not reach the LLM endpoint: {error.reason}"
            ) from error

        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise RuntimeError("LLM endpoint returned invalid JSON.") from error
        choices = payload.get("choices") if isinstance(payload, dict) else None
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        response_content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(response_content, str):
            raise RuntimeError("LLM endpoint returned an unexpected response.")
        try:
            revised = json.loads(response_content)
        except json.JSONDecodeError as error:
            raise RuntimeError(
                "LLM did not return valid revised record JSON."
            ) from error
        if (
            not isinstance(revised, dict)
            or not isinstance(revised.get("content"), str)
        ):
            raise RuntimeError(
                "LLM response must contain a plain-text 'content' field."
            )
        return normalize_content(revised["content"])
