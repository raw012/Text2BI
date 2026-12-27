import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from .ai_access import add_usage, note, usable

log = logging.getLogger("text2bi")
T = TypeVar("T", bound=BaseModel)
SKILLS_ROOT = Path(__file__).resolve().parents[2] / "skills"


@lru_cache(maxsize=8)
def load_skill(skill_name: str) -> str:
    path = SKILLS_ROOT / skill_name / "SKILL.md"
    return path.read_text(encoding="utf-8")


def _extract_json(text: str) -> dict[str, Any] | None:
    cleaned = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            return json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            return None


def _ask(messages: list, *, vision: bool = False) -> str | None:
    """One call to the current AI account. Returns None when AI is unavailable, so rules take over."""
    access = usable()
    model_name = access and (access.vision_model if vision else access.model)
    if not model_name:
        return None
    from langchain_openai import ChatOpenAI

    try:
        response = ChatOpenAI(
            model=model_name,
            api_key=access.key,
            base_url=access.base_url,
            timeout=45,
            max_retries=0,
        ).invoke(messages)
    except Exception as exc:
        # Error text from a provider can repeat part of the key, so only the kind is logged.
        status = getattr(exc, "status_code", None)
        log.warning("AI call failed: %s %s", type(exc).__name__, status or "")
        if not vision:
            reason = {401: "the key was not accepted", 402: "the account has no credit left", 403: "the key may not use this model",
                      404: "the model was not found", 429: "the account's limit is reached"}.get(status, "it did not answer")
            note(f"The AI service could not help ({reason}), so fixed rules finished this dashboard.")
        return None
    if access.shared:
        used = (response.usage_metadata or {}).get("total_tokens")
        text = str(messages) + str(response.content)
        add_usage(used or len(text) // 3)  # estimate when the service reports nothing
    return str(response.content)


def _parse(text: str | None, output_model: type[T]) -> T | None:
    # Validation catches unsafe output; the deterministic fallbacks then keep the workflow available.
    try:
        parsed = _extract_json(text) if text else None
        return output_model.model_validate(parsed) if parsed else None
    except Exception:
        return None


def qwen_structured(
    skill_name: str,
    task: str,
    payload: dict[str, Any],
    output_model: type[T],
) -> T | None:
    """Ask the AI to reason over trusted metadata, then validate its JSON contract."""
    return _parse(
        _ask([
            (
                "system",
                f"{load_skill(skill_name)}\n\n"
                "Apply the Data Integrity Rules strictly. Reason from the supplied metadata only. "
                "Never invent fields, values, calculations, or trends. Return one valid JSON object "
                f"matching this JSON schema:\n{json.dumps(output_model.model_json_schema())}",
            ),
            ("human", json.dumps({"task": task, "input": payload}, default=str)),
        ]),
        output_model,
    )


def qwen_vision_structured(
    skill_name: str,
    task: str,
    payload: dict[str, Any],
    screenshot_base64: str | None,
    output_model: type[T],
) -> T | None:
    """Ask the AI to review a screenshot while preserving a typed result."""
    if not screenshot_base64:
        return None
    from langchain_core.messages import HumanMessage, SystemMessage

    return _parse(
        _ask([
            SystemMessage(content=(
                f"{load_skill(skill_name)}\n\n"
                "Evaluate the supplied screenshot, not an imagined dashboard. "
                "Return visual or usability issues only; never judge or alter numeric accuracy. "
                f"Return JSON matching:\n{json.dumps(output_model.model_json_schema())}"
            )),
            HumanMessage(content=[
                {"type": "text", "text": json.dumps({"task": task, "input": payload}, default=str)},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{screenshot_base64}"}},
            ]),
        ], vision=True),
        output_model,
    )
