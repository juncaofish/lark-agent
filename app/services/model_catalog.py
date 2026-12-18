import re
from dataclasses import dataclass

from app.config import Settings

KNOWN_AGY_MODELS: dict[str, tuple[str, str]] = {
    "gemini-4-neon-xhigh": ("AGY · Gemini 4 Neon (XHigh)", "AGY Neon-XHigh"),
    "gemini-4-neon-high": ("AGY · Gemini 4 Neon (High)", "AGY Neon-High"),
    "gemini-4-neon-medium": ("AGY · Gemini 4 Neon (Medium)", "AGY Neon-Med"),
    "gemini-4-neon-low": ("AGY · Gemini 4 Neon (Low)", "AGY Neon-Low"),
    "gemini-4-carbon-high": ("AGY · Gemini 4 Carbon (High)", "AGY Carbon-High"),
    "gemini-4-carbon-medium": ("AGY · Gemini 4 Carbon (Medium)", "AGY Carbon-Med"),
    "gemini-4-carbon-low": ("AGY · Gemini 4 Carbon (Low)", "AGY Carbon-Low"),
    "gemini-4-hydrogen-xhigh": ("AGY · Gemini 4 Hydrogen (XHigh)", "AGY Hydrogen-XHigh"),
    "gemini-4-hydrogen-high": ("AGY · Gemini 4 Hydrogen (High)", "AGY Hydrogen-High"),
    "gemini-4-hydrogen-medium": ("AGY · Gemini 4 Hydrogen (Medium)", "AGY Hydrogen-Med"),
    "gemini-4-hydrogen-low": ("AGY · Gemini 4 Hydrogen (Low)", "AGY Hydrogen-Low"),
    "gemini-pro-orchestrator-neon": ("AGY · Orchestrator (Neon)", "AGY Orch-Neon"),
    "gemini-pro-orchestrator": ("AGY · Orchestrator (Carbon)", "AGY Orch-Carbon"),
    "claude-opus-5-5-high": ("AGY · Claude Opus 5.5 (High)", "AGY Opus-High"),
    "claude-opus-5-5-medium": ("AGY · Claude Opus 5.5 (Medium)", "AGY Opus-Med"),
    "claude-opus-5-5-low": ("AGY · Claude Opus 5.5 (Low)", "AGY Opus-Low"),
    "claude-sonnet-5-5-high": ("AGY · Claude Sonnet 5.5 (High)", "AGY Sonnet-High"),
    "claude-sonnet-5-5-medium": ("AGY · Claude Sonnet 5.5 (Medium)", "AGY Sonnet-Med"),
    "claude-sonnet-5-5-low": ("AGY · Claude Sonnet 5.5 (Low)", "AGY Sonnet-Low"),
}

EXTRA_AGY_ALIASES: dict[str, str] = {
    "agy-neon-high": "gemini-4-neon-high",
    "neon-high": "gemini-4-neon-high",
    "neon-low": "gemini-4-neon-low",
    "agy-carbon-low": "gemini-4-carbon-low",
    "carbon-low": "gemini-4-carbon-low",
    "carbon-high": "gemini-4-carbon-high",
    "agy-hydrogen-low": "gemini-4-hydrogen-low",
    "hydrogen-low": "gemini-4-hydrogen-low",
    "hydrogen-high": "gemini-4-hydrogen-high",
    "orchestrator": "gemini-pro-orchestrator",
    "agy-sonnet-medium": "claude-sonnet-5-5-medium",
    "sonnet": "claude-sonnet-5-5-medium",
    "claude": "claude-sonnet-5-5-medium",
    "agy-opus-medium": "claude-opus-5-5-medium",
    "opus": "claude-opus-5-5-medium",
}

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,80}$")


@dataclass(frozen=True)
class ModelOption:
    key: str
    backend: str
    model: str
    label: str
    short_label: str
    button_label: str = ""
    aliases: tuple[str, ...] = ()


def build_model_catalog(settings: Settings) -> tuple[ModelOption, ...]:
    codex_model = settings.codex_model
    return (
        ModelOption(
            key="codex",
            backend="codex",
            model=codex_model,
            label=f"Codex · {codex_model}",
            short_label="Codex",
            button_label=f"Codex ({codex_model})",
            aliases=("openai", codex_model.lower()),
        ),
        ModelOption(
            key="agy-neon-medium",
            backend="agy",
            model="gemini-4-neon-medium",
            label="AGY · Gemini 4 Neon (Medium)",
            short_label="AGY Neon-Med",
            button_label="AGY · Neon (Medium)",
            aliases=("neon", "neon-medium", "neon-med"),
        ),
        ModelOption(
            key="agy-carbon-medium",
            backend="agy",
            model="gemini-4-carbon-medium",
            label="AGY · Gemini 4 Carbon (Medium)",
            short_label="AGY Carbon-Med",
            button_label="AGY · Carbon (Medium)",
            aliases=("carbon", "carbon-medium", "carbon-med"),
        ),
        ModelOption(
            key="agy-hydrogen-medium",
            backend="agy",
            model="gemini-4-hydrogen-medium",
            label="AGY · Gemini 4 Hydrogen (Medium)",
            short_label="AGY Hydrogen-Med",
            button_label="AGY · Hydrogen (Medium)",
            aliases=("hydrogen", "hydrogen-medium", "hydrogen-med", "flash"),
        ),
    )


def default_model_option(settings: Settings) -> ModelOption:
    if settings.agent_backend == "agy":
        return describe_selection("agy", settings.agy_model, settings)
    return describe_selection("codex", settings.codex_model, settings)


def describe_selection(backend: str, model: str, settings: Settings) -> ModelOption:
    for option in build_model_catalog(settings):
        if option.backend == backend and option.model == model:
            return option
    if backend == "agy":
        if model in KNOWN_AGY_MODELS:
            label, short_label = KNOWN_AGY_MODELS[model]
            return ModelOption(
                key=f"agy:{model}",
                backend="agy",
                model=model,
                label=label,
                short_label=short_label,
                button_label=short_label,
            )
        return ModelOption(
            key=f"agy:{model}",
            backend="agy",
            model=model,
            label=f"AGY · {model}",
            short_label=f"AGY {model[:20]}",
            button_label=f"AGY · {model}",
        )
    return ModelOption(
        key=f"codex:{model}",
        backend="codex",
        model=model,
        label=f"Codex · {model}",
        short_label="Codex",
        button_label=f"Codex ({model})",
    )


def resolve_model_selection(raw_target: str, settings: Settings) -> ModelOption | None:
    target = raw_target.strip().lower()
    if not target:
        return None
    if target == "agy":
        return describe_selection("agy", settings.agy_model, settings)
    for option in build_model_catalog(settings):
        if target in {option.key, option.model.lower(), *option.aliases}:
            return option
    if target in EXTRA_AGY_ALIASES:
        return describe_selection("agy", EXTRA_AGY_ALIASES[target], settings)
    if target in KNOWN_AGY_MODELS:
        return describe_selection("agy", target, settings)
    if ":" in raw_target:
        prefix, _, custom_model = raw_target.strip().partition(":")
        backend = prefix.strip().lower()
        cleaned = custom_model.strip()
        if backend in {"codex", "agy"} and _MODEL_ID_RE.fullmatch(cleaned):
            return describe_selection(backend, cleaned, settings)
    return None
