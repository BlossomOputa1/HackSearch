"""Thin Gemini Interactions API wrapper with model fallback and JSON parsing."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from src.config import Config


def parse_json_response(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def generate_json(
    config: Config,
    system_instruction: str,
    prompt: str,
    schema: dict[str, Any],
    logger: logging.Logger,
    timeout_ms: int = 60_000,
    attempts_per_model: int = 2,
) -> dict[str, Any] | None:
    """Return the parsed structured response, or None if every model/attempt failed."""
    from google import genai  # imported lazily so --refresh never needs the SDK

    client = genai.Client(api_key=config.gemini_api_key, http_options={"timeout": timeout_ms})
    models = [config.gemini_model]
    if config.gemini_fallback_model and config.gemini_fallback_model != config.gemini_model:
        models.append(config.gemini_fallback_model)

    for model in models:
        for attempt in range(1, attempts_per_model + 1):
            try:
                logger.info("Gemini call (model=%s, attempt=%d)...", model, attempt)
                interaction = client.interactions.create(
                    model=model,
                    system_instruction=system_instruction,
                    input=prompt,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema,
                    },
                    generation_config={"thinking_level": "low"},
                    store=False,
                )
                if not interaction.output_text:
                    raise ValueError("empty response")
                return parse_json_response(interaction.output_text)
            except Exception as exc:  # noqa: BLE001 - surface any SDK/network/parse failure
                logger.warning("Gemini call failed (model=%s, attempt=%d): %s", model, attempt, exc)
                if attempt < attempts_per_model:
                    time.sleep(2.0 * attempt)
    return None
