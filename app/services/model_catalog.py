import re
from dataclasses import dataclass

from app.config import Settings

KNOWN_CODEX_MODELS: dict[str, tuple[str, str]] = {
    "gpt-6.3-astra": ("Codex · GPT-6.3-Astra", "Codex 6.3-Astra"),
    "gpt-6.2-astra": ("Codex · GPT-6.2-Astra", "Codex 6.2-Astra"),
    "gpt-6.2-sol": ("Codex · GPT-6.2-Sol", "Codex 6.2-Sol"),
    "gpt-6.1-terra": ("Codex · GPT-6.1-Terra", "Codex 6.1-Terra"),
    "gpt-6.1-sol": ("Codex · GPT-6.1-Sol", "Codex 6.1-Sol"),
    "gpt-6-astra": ("Codex · GPT-6-Astra", "Codex 6-Astra"),
    "gpt-6-sol": ("Codex · GPT-6-Sol", "Codex 6-Sol"),
    "gpt-6-luna": ("Codex · GPT-6-Luna", "Codex 6-Luna"),
    "gpt-5.6-sol": ("Codex · GPT-5.6-Sol", "Codex 5.6-Sol"),
    "gpt-5.6-luna": ("Codex · GPT-5.6-Luna", "Codex 5.6-Luna"),
}

KNOWN_AGY_MODELS: dict[str, tuple[str, str]] = {
    "gemini-4-neon-xhigh": ("AGY · Gemini 4 Neon (XHigh)", "AGY Neon-XHigh"),
    "gemini-4-neon-high": ("AGY · Gemini 4 Neon (High)", "AGY Neon-High"),
    "gemini-4-neon-medium": ("AGY · Gemini 4 Neon (Medium)", "AGY Neon-Med"),
    "gemini-4-neon-low": ("AGY · Gemini 4 Neon (Low)", "AGY Neon-Low"),
    "gemini-4-carbon-high": ("AGY · Gemini 4 Carbon (High)", "AGY Carbon-High"),
    "gemini-4-carbon-medium": ("AGY · Gemini 4 Carbon (Medium)", "AGY Carbon-Med"),
    "gemini-4-carbon-low": ("AGY · Gemini 4 Carbon (Low)", "AGY Carbon-Low"),
    "gemini-helium-xhigh": ("AGY · Gemini Helium (XHigh)", "AGY Helium-XHigh"),
    "gemini-helium-high": ("AGY · Gemini Helium (High)", "AGY Helium-High"),
    "gemini-helium-medium": ("AGY · Gemini Helium (Medium)", "AGY Helium-Med"),
    "gemini-helium-low": ("AGY · Gemini Helium (Low)", "AGY Helium-Low"),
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

EXTRA_CODEX_ALIASES: dict[str, str] = {
    "astra": "gpt-6.3-astra",
    "6.3": "gpt-6.3-astra",
    "6.3-astra": "gpt-6.3-astra",
    "gpt-6.3": "gpt-6.3-astra",
    "terra": "gpt-6.1-terra",
    "6.1-terra": "gpt-6.1-terra",
}

EXTRA_AGY_ALIASES: dict[str, str] = {
    "agy-neon-xhigh": "gemini-4-neon-xhigh",
    "neon-xhigh": "gemini-4-neon-xhigh",
    "agy-neon-high": "gemini-4-neon-high",
    "neon-high": "gemini-4-neon-high",
    "agy-neon-low": "gemini-4-neon-low",
    "neon-low": "gemini-4-neon-low",
    "agy-carbon-high": "gemini-4-carbon-high",
    "carbon-high": "gemini-4-carbon-high",
    "agy-carbon-low": "gemini-4-carbon-low",
    "carbon-low": "gemini-4-carbon-low",
    "helium": "gemini-helium-medium",
    "helium-med": "gemini-helium-medium",
    "helium-medium": "gemini-helium-medium",
    "agy-helium-medium": "gemini-helium-medium",
    "helium-high": "gemini-helium-high",
    "agy-helium-high": "gemini-helium-high",
    "helium-xhigh": "gemini-helium-xhigh",
    "agy-helium-xhigh": "gemini-helium-xhigh",
    "helium-low": "gemini-helium-low",
    "agy-helium-low": "gemini-helium-low",
    "agy-hydrogen-xhigh": "gemini-4-hydrogen-xhigh",
    "hydrogen-xhigh": "gemini-4-hydrogen-xhigh",
    "agy-hydrogen-high": "gemini-4-hydrogen-high",
    "hydrogen-high": "gemini-4-hydrogen-high",
    "agy-hydrogen-low": "gemini-4-hydrogen-low",
    "hydrogen-low": "gemini-4-hydrogen-low",
    "orchestrator": "gemini-pro-orchestrator",
    "orch": "gemini-pro-orchestrator",
    "orch-carbon": "gemini-pro-orchestrator",
    "orchestrator-carbon": "gemini-pro-orchestrator",
    "orch-neon": "gemini-pro-orchestrator-neon",
    "orchestrator-neon": "gemini-pro-orchestrator-neon",
    "agy-sonnet-high": "claude-sonnet-5-5-high",
    "sonnet-high": "claude-sonnet-5-5-high",
    "agy-sonnet-medium": "claude-sonnet-5-5-medium",
    "sonnet-med": "claude-sonnet-5-5-medium",
    "sonnet-medium": "claude-sonnet-5-5-medium",
    "sonnet": "claude-sonnet-5-5-medium",
    "claude": "claude-sonnet-5-5-medium",
    "agy-sonnet-low": "claude-sonnet-5-5-low",
    "sonnet-low": "claude-sonnet-5-5-low",
    "agy-opus-high": "claude-opus-5-5-high",
    "opus-high": "claude-opus-5-5-high",
    "agy-opus-medium": "claude-opus-5-5-medium",
    "opus-med": "claude-opus-5-5-medium",
    "opus-medium": "claude-opus-5-5-medium",
    "opus": "claude-opus-5-5-medium",
    "agy-opus-low": "claude-opus-5-5-low",
    "opus-low": "claude-opus-5-5-low",
}

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,80}$")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9.]+")


@dataclass(frozen=True)
class ModelOption:
    key: str
    backend: str
    model: str
    label: str
    short_label: str
    button_label: str = ""
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelCatalogGroup:
    group_id: str
    title: str
    options: tuple[ModelOption, ...]


@dataclass(frozen=True)
class ModelCatalogView:
    quick_options: tuple[ModelOption, ...]
    groups: tuple[ModelCatalogGroup, ...]
    all_options: tuple[ModelOption, ...]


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


def build_model_catalog_view(
    settings: Settings,
    *,
    live_codex_models: tuple[tuple[str, str], ...] = (),
    live_agy_models: tuple[tuple[str, str], ...] = (),
) -> ModelCatalogView:
    core = list(build_model_catalog(settings))
    quick: list[ModelOption] = list(core)
    seen_quick = {(opt.backend, opt.model) for opt in quick}

    for extra_backend, extra_model in (
        ("codex", "gpt-6.3-astra"),
        ("agy", "gemini-4-neon-high"),
        ("agy", "claude-opus-5-5-high"),
        ("agy", "claude-sonnet-5-5-medium"),
    ):
        if (extra_backend, extra_model) not in seen_quick:
            quick.append(describe_selection(extra_backend, extra_model, settings))
            seen_quick.add((extra_backend, extra_model))

    codex_items: list[ModelOption] = []
    seen_codex: set[str] = set()
    codex_sources = list(live_codex_models) or [
        (mid, label.removeprefix("Codex · ")) for mid, (label, _) in KNOWN_CODEX_MODELS.items()
    ]
    if settings.codex_model not in {mid for mid, _ in codex_sources}:
        codex_sources.insert(0, (settings.codex_model, settings.codex_model))
    for model_id, display_name in codex_sources:
        if not model_id or model_id in seen_codex:
            continue
        seen_codex.add(model_id)
        opt = describe_selection(
            "codex", model_id, settings, display_name=display_name
        )
        codex_items.append(opt)

    agy_sources = list(live_agy_models) or [
        (mid, label.removeprefix("AGY · ")) for mid, (label, _) in KNOWN_AGY_MODELS.items()
    ]
    gemini_items: list[ModelOption] = []
    claude_items: list[ModelOption] = []
    seen_agy: set[str] = set()
    for model_id, display_name in agy_sources:
        if not model_id or model_id in seen_agy:
            continue
        seen_agy.add(model_id)
        opt = describe_selection("agy", model_id, settings, display_name=display_name)
        if model_id.startswith("claude-") or "claude" in display_name.lower():
            claude_items.append(opt)
        else:
            gemini_items.append(opt)

    groups: list[ModelCatalogGroup] = []
    if codex_items:
        groups.append(
            ModelCatalogGroup(
                group_id="codex",
                title=f"更多 Codex 模型（{len(codex_items)}）",
                options=tuple(codex_items),
            )
        )
    if gemini_items:
        groups.append(
            ModelCatalogGroup(
                group_id="agy_gemini",
                title=f"全部 AGY · Gemini 模型（{len(gemini_items)}）",
                options=tuple(gemini_items),
            )
        )
    if claude_items:
        groups.append(
            ModelCatalogGroup(
                group_id="agy_claude",
                title=f"全部 AGY · Claude 模型（{len(claude_items)}）",
                options=tuple(claude_items),
            )
        )

    all_opts: list[ModelOption] = []
    seen_all: set[tuple[str, str]] = set()
    for candidate in (*quick, *codex_items, *gemini_items, *claude_items):
        pair = (candidate.backend, candidate.model)
        if pair not in seen_all:
            seen_all.add(pair)
            all_opts.append(candidate)

    return ModelCatalogView(
        quick_options=tuple(quick),
        groups=tuple(groups),
        all_options=tuple(all_opts),
    )


def default_model_option(settings: Settings) -> ModelOption:
    if settings.agent_backend == "agy":
        return describe_selection("agy", settings.agy_model, settings)
    return describe_selection("codex", settings.codex_model, settings)


def describe_selection(
    backend: str,
    model: str,
    settings: Settings,
    *,
    display_name: str = "",
) -> ModelOption:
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
                button_label=label.removeprefix("AGY · "),
            )
        clean_name = display_name.removeprefix("AGY · ").strip() or model
        return ModelOption(
            key=f"agy:{model}",
            backend="agy",
            model=model,
            label=f"AGY · {clean_name}",
            short_label=f"AGY {model[:20]}",
            button_label=clean_name,
        )
    if model in KNOWN_CODEX_MODELS:
        label, short_label = KNOWN_CODEX_MODELS[model]
        return ModelOption(
            key=f"codex:{model}",
            backend="codex",
            model=model,
            label=label,
            short_label=short_label,
            button_label=label,
        )
    clean_codex = display_name.removeprefix("Codex · ").strip() or model
    return ModelOption(
        key=f"codex:{model}",
        backend="codex",
        model=model,
        label=f"Codex · {clean_codex}",
        short_label=f"Codex {model[:18]}",
        button_label=f"Codex ({clean_codex})",
    )


def _normalize_tokens(text: str) -> tuple[str, ...]:
    cleaned = text.strip().lower().replace("5.5", "5-5")
    parts = [tok for tok in _TOKEN_SPLIT_RE.split(cleaned) if tok]
    expanded: list[str] = []
    for part in parts:
        if part == "med":
            expanded.append("medium")
        else:
            expanded.append(part)
    return tuple(expanded)


def _option_search_tokens(option: ModelOption) -> tuple[str, ...]:
    raw = " ".join(
        (
            option.backend,
            option.key,
            option.model,
            option.label,
            option.short_label,
            option.button_label,
            *option.aliases,
        )
    )
    return _normalize_tokens(raw)


def search_model_options(
    raw_target: str,
    settings: Settings,
    *,
    extra_options: tuple[ModelOption, ...] = (),
) -> tuple[ModelOption, ...]:
    query_tokens = _normalize_tokens(raw_target)
    if not query_tokens:
        return ()
    view = build_model_catalog_view(settings)
    pool: list[ModelOption] = list(view.all_options)
    seen = {(opt.backend, opt.model) for opt in pool}
    for opt in extra_options:
        if (opt.backend, opt.model) not in seen:
            pool.append(opt)
            seen.add((opt.backend, opt.model))

    exact_slug = "-".join(query_tokens)
    for opt in pool:
        model_slug = "-".join(_normalize_tokens(opt.model))
        clean_label = opt.label.removeprefix("AGY · ").removeprefix("Codex · ")
        label_slug = "-".join(_normalize_tokens(clean_label))
        if exact_slug in {model_slug, label_slug}:
            return (opt,)

    exact_token_matches: list[ModelOption] = []
    prefix_matches: list[ModelOption] = []
    for opt in pool:
        haystack = set(_option_search_tokens(opt))
        if all(tok in haystack for tok in query_tokens):
            exact_token_matches.append(opt)
        elif all(
            tok in haystack or (len(tok) >= 3 and any(item.startswith(tok) for item in haystack))
            for tok in query_tokens
        ):
            prefix_matches.append(opt)
    if exact_token_matches:
        return tuple(exact_token_matches)
    return tuple(prefix_matches)


def resolve_model_selection(
    raw_target: str,
    settings: Settings,
    *,
    extra_options: tuple[ModelOption, ...] = (),
) -> ModelOption | None:
    target = raw_target.strip().lower()
    if not target:
        return None
    if target == "agy":
        return describe_selection("agy", settings.agy_model, settings)
    if target == "codex":
        return describe_selection("codex", settings.codex_model, settings)
    for option in (*build_model_catalog(settings), *extra_options):
        known_names = {
            option.key.lower(),
            option.model.lower(),
            *(a.lower() for a in option.aliases),
        }
        if target in known_names:
            return option
    if target in EXTRA_AGY_ALIASES:
        return describe_selection("agy", EXTRA_AGY_ALIASES[target], settings)
    if target in EXTRA_CODEX_ALIASES:
        return describe_selection("codex", EXTRA_CODEX_ALIASES[target], settings)
    if target in KNOWN_AGY_MODELS:
        return describe_selection("agy", target, settings)
    if target in KNOWN_CODEX_MODELS:
        return describe_selection("codex", target, settings)
    if ":" in raw_target:
        prefix, _, custom_model = raw_target.strip().partition(":")
        backend = prefix.strip().lower()
        cleaned = custom_model.strip()
        if backend in {"codex", "agy"} and _MODEL_ID_RE.fullmatch(cleaned):
            return describe_selection(backend, cleaned, settings)
    candidates = search_model_options(raw_target, settings, extra_options=extra_options)
    if len(candidates) == 1:
        return candidates[0]
    return None
