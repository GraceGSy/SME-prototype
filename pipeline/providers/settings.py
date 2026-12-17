"""Provider selection and call limits saved with each run's configuration."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_MODEL = "claude-sonnet-5-5"
Thinking = Literal["disabled", "adaptive", "between_tools"]
# Models that return a 400 for thinking {"type": "disabled"}; "between_tools" is their off switch.
NO_DISABLED_THINKING = ("claude-sonnet-5-5",)
# Only these accept thinking {"type": "between_tools"}.
BETWEEN_TOOLS_THINKING = ("claude-sonnet-5-5",)


def check_thinking(model: str, thinking: str) -> None:
    """Fail before a paid call when the model would reject this thinking mode."""
    if thinking == "disabled" and model in NO_DISABLED_THINKING:
        raise ValueError(
            f"{model} rejects disabled thinking; use 'between_tools' to keep it off, or 'adaptive'"
        )
    if thinking == "between_tools" and model not in BETWEEN_TOOLS_THINKING:
        raise ValueError(f"{model} does not accept 'between_tools' thinking; use 'disabled'")


class ModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    provider: Literal["anthropic"] = "anthropic"
    name: str = DEFAULT_MODEL
    max_tokens: int = Field(default=1024, gt=0)
    effort: Literal["low", "medium", "high"] = "low"
    # Off by default, as before; Sonnet 5.5's off switch is "between_tools", not "disabled".
    thinking: Thinking = "between_tools"
    max_input_tokens: int | None = Field(default=None, gt=0)
    max_prompt_characters: int | None = Field(default=None, gt=0)
    context_management_trigger_tokens: int = Field(default=50_000, gt=0)
    max_api_responses_per_process: int | None = Field(default=None, gt=0)
    max_session_input_tokens: int | None = Field(default=None, gt=0)
    max_session_output_tokens: int | None = Field(default=None, gt=0)

    def result_settings(self) -> dict:
        """Exclude stop-only guards, not settings that affect generated content."""
        return self.model_dump(
            exclude={
                "max_input_tokens",
                "max_prompt_characters",
                "max_api_responses_per_process",
                "max_session_input_tokens",
                "max_session_output_tokens",
            }
        )

    @model_validator(mode="after")
    def validate_selection(self) -> "ModelSettings":
        if not self.name or self.name.strip() != self.name:
            raise ValueError("Model name must be non-empty with no surrounding whitespace")
        check_thinking(self.name, self.thinking)
        return self
