import json
import logging
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar, get_origin

import httpx
from pydantic import BaseModel

from .ai_access import add_usage, note, usable

log = logging.getLogger("text2bi")
T = TypeVar("T", bound=BaseModel)
LONGEST_WAIT = 65  # seconds; per-minute limits reset within this, daily ones do not
SKILLS_ROOT = Path(__file__).resolve().parents[2] / "skills"


@lru_cache(maxsize=8)
def load_skill(skill_name: str) -> str:
    path = SKILLS_ROOT / skill_name / "SKILL.md"
    return path.read_text(encoding="utf-8")


def _extract_json(text: str) -> dict[str, Any] | None:
    text = re.sub(r"<reasoning>.*?</reasoning>", "", text, flags=re.S)  # Bedrock puts the model's thinking first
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


def _slim(value: Any) -> Any:
    """Drop empty entries, which say nothing but still cost tokens."""
    if isinstance(value, dict):
        slim = {key: _slim(item) for key, item in value.items()}
        return {key: item for key, item in slim.items() if item is not None and item != [] and item != {} and item != ""}
    return [_slim(item) for item in value] if isinstance(value, (list, tuple)) else value


def _compact(value: Any) -> str:
    return json.dumps(_slim(json.loads(json.dumps(value, default=str))), separators=(",", ":"), ensure_ascii=False)


@lru_cache(maxsize=16)
def _schema(model: type[BaseModel]) -> str:
    """The JSON schema without the generated titles, which only repeat the field names."""
    def strip(node: Any, names: bool = False) -> Any:
        if isinstance(node, dict):
            # Under "properties" the keys are field names, so a field called "title" stays.
            return {key: strip(item, key in {"properties", "$defs"} and not names) for key, item in node.items()
                    if names or key != "title"}
        return [strip(item) for item in node] if isinstance(node, list) else node
    return json.dumps(strip(model.model_json_schema()), separators=(",", ":"), ensure_ascii=False)


def _wait_for(exc: Exception) -> float | None:
    """How long a busy service asks us to wait, or None when waiting would not help."""
    if getattr(exc, "status_code", None) != 429:
        return None
    try:
        seconds = float(exc.response.headers.get("retry-after"))
    except (AttributeError, TypeError, ValueError):
        return None
    return seconds + 1 if 0 <= seconds <= LONGEST_WAIT else None


class AwsSignature(httpx.Auth):
    """Signs each request with the short-lived credentials of the machine's AWS role."""
    requires_request_body = True

    def auth_flow(self, request):
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.session import Session

        region = request.url.host.split(".")[1]
        signed = AWSRequest(request.method, str(request.url), data=request.content, headers={"Content-Type": "application/json"})
        SigV4Auth(Session().get_credentials(), "bedrock", region).add_auth(signed)
        request.headers.pop("authorization", None)
        request.headers.update(dict(signed.headers))
        yield request


def _ask(messages: list, *, vision: bool = False) -> str | None:
    """One call to the current AI account. Returns None when AI is unavailable, so rules take over."""
    access = usable()
    model_name = access and (access.vision_model if vision else access.model)
    if not model_name:
        return None
    from langchain_openai import ChatOpenAI

    # Short reasoning keeps these open models inside the small limits of free plans.
    extra = {"reasoning_effort": "low"} if "gpt-oss" in model_name else {}
    if access.signed:
        extra["http_client"] = httpx.Client(auth=AwsSignature(), timeout=45)
    model = ChatOpenAI(model=model_name, api_key=access.key, base_url=access.base_url, timeout=45, max_retries=0, **extra)
    waited = 0.0
    try:
        for attempt in range(5):
            try:
                response = model.invoke(messages)
                break
            except Exception as exc:
                wait = _wait_for(exc)
                if wait is None or attempt == 4 or waited + wait > 150:
                    raise
                waited += wait
                time.sleep(wait)
    except Exception as exc:
        # Error text from a provider can repeat part of the key, so only the kind is logged.
        status = getattr(exc, "status_code", None)
        log.warning("AI call failed: %s %s", type(exc).__name__, status or "")
        if not vision:
            reason = {401: "the key was not accepted", 402: "the account has no credit left", 403: "the key may not use this model",
                      404: "the model was not found", 413: "the request is too large for the account's limit", 429: "the account's limit is reached"}.get(status, "it did not answer")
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
        if parsed:
            # Empty lists are left out of what we send, so a model may leave them out as well.
            for name, field in output_model.model_fields.items():
                if field.is_required() and get_origin(field.annotation) is list:
                    parsed.setdefault(name, [])
            return output_model.model_validate(parsed)
    except Exception:
        pass
    if text:
        note("One AI answer could not be used, so fixed rules finished that step.")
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
                f"matching this JSON schema:\n{_schema(output_model)}",
            ),
            ("human", _compact({"task": task, "input": payload})),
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
                f"Return JSON matching:\n{_schema(output_model)}"
            )),
            HumanMessage(content=[
                {"type": "text", "text": _compact({"task": task, "input": payload})},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{screenshot_base64}"}},
            ]),
        ], vision=True),
        output_model,
    )
