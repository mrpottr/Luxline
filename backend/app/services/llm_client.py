"""Provider-agnostic LLMClient abstraction and GeminiClient using google-genai."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import Any, Callable, Protocol

from backend.app.core.config import settings

logger = logging.getLogger(__name__)


@dataclass
class ToolCallTrace:
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


@dataclass
class LLMGenerationResult:
    text: str
    tool_traces: list[ToolCallTrace] = field(default_factory=list)
    provider: str = "gemini"
    model: str = ""


class LLMClient(Protocol):
    """Provider-agnostic interface for tool-calling chat completion."""

    provider_name: str

    def generate_with_tools(
        self,
        *,
        system_instruction: str,
        history: list[dict[str, str]],
        user_message: str,
        tool_declarations: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]],
        max_tool_iterations: int = 4,
    ) -> LLMGenerationResult:
        ...


class GeminiClient:
    """Gemini client powered by the official `google-genai` SDK with manual tool control."""

    provider_name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
    ) -> None:
        self.api_key = (api_key or settings.gemini_api_key or "").strip()
        self.model_name = (model_name or settings.nexora_gemini_model or "gemini-helium").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def generate_with_tools(
        self,
        *,
        system_instruction: str,
        history: list[dict[str, str]],
        user_message: str,
        tool_declarations: list[dict[str, Any]],
        tool_executor: Callable[[str, dict[str, Any]], dict[str, Any]],
        max_tool_iterations: int = 4,
    ) -> LLMGenerationResult:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key)

        declarations = [
            types.FunctionDeclaration(
                name=decl["name"],
                description=decl["description"],
                parameters_json_schema=decl["parameters"],
            )
            for decl in tool_declarations
        ]
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[types.Tool(function_declarations=declarations)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.2,
        )

        contents: list[types.Content] = []
        for turn in history[-8:]:
            role = "model" if turn.get("role") == "assistant" else "user"
            text = str(turn.get("content") or "").strip()
            if text:
                contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_message)]))

        traces: list[ToolCallTrace] = []
        response = None
        for _ in range(max_tool_iterations):
            response = client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config,
            )
            function_calls = getattr(response, "function_calls", None) or []
            if not function_calls:
                return LLMGenerationResult(
                    text=(getattr(response, "text", None) or "").strip(),
                    tool_traces=traces,
                    provider=self.provider_name,
                    model=self.model_name,
                )

            # Preserve all model-generated steps (including thoughts/calls) cleanly
            if getattr(response, "candidates", None) and response.candidates[0].content:
                contents.append(response.candidates[0].content)

            response_parts: list[types.Part] = []
            for fc in function_calls:
                fn_name = str(getattr(fc, "name", "") or "")
                fn_args = dict(getattr(fc, "args", None) or {})
                try:
                    tool_out = tool_executor(fn_name, fn_args)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Tool %s failed: %s", fn_name, exc)
                    tool_out = {"error": str(exc)}
                traces.append(ToolCallTrace(name=fn_name, arguments=fn_args, result=tool_out))
                response_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response=tool_out,
                        id=getattr(fc, "id", None),
                    )
                )
            contents.append(types.Content(role="user", parts=response_parts))

        # Final synthesis turn without allowing infinite tool loops
        final_config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.2,
        )
        final_resp = client.models.generate_content(
            model=self.model_name,
            contents=contents,
            config=final_config,
        )
        return LLMGenerationResult(
            text=(getattr(final_resp, "text", None) or "").strip(),
            tool_traces=traces,
            provider=self.provider_name,
            model=self.model_name,
        )
