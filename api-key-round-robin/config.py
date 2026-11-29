import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ENV_FILE = Path(__file__).with_name(".env")
KEY_NAME = re.compile(r"(?P<group>GEMINI|[A-Z][A-Z0-9_]*_MODEL)_API_KEY(?:_(?P<number>[1-9][0-9]*))?")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def model_id(name: str) -> str:
    return name.strip().removeprefix("models/")


@dataclass(frozen=True)
class Route:
    path: str
    models: tuple[str, ...]
    keys: tuple[str, ...] = field(repr=False)
    rpm: int
    rpd: int
    embedding: bool = False
    upstream_model: str | None = None

    def is_decision(self, model: str) -> bool:
        return (self.upstream_model or model) == "gemini-decision-1"


@dataclass(frozen=True)
class Config:
    env: str
    host: str
    port: int
    token: str = field(repr=False)
    timeout: int
    cooldown: int
    routes: tuple[Route, ...]


def load_config(source: dict[str, str | None] | None = None) -> Config:
    if source is None:
        file_values = dotenv_values(ENV_FILE, interpolate=False)
        source = {k.upper(): v for k, v in file_values.items()}
        source.update({k.upper(): v for k, v in os.environ.items()})

    def get(name: str, default: str = "") -> str:
        return (source.get(name) or "").strip() or default

    def number(name: str, default: int, min_value: int = 0, max_value: int | None = None) -> int:
        try:
            value = int(get(name, str(default)))
        except ValueError:
            raise ValueError(f"{name} must be an integer") from None
        if value < min_value or (max_value is not None and value > max_value):
            raise ValueError(f"{name} is out of range")
        return value

    def models(names: str) -> tuple[str, ...]:
        return tuple(dict.fromkeys(model_id(name) for name in names.split(",") if name.strip()))

    def route(
        group: str, path: str, names: tuple[str, ...], keys: tuple[str, ...], *,
        embedding: bool = False, upstream_model: str | None = None,
    ) -> Route:
        if not names or any(not MODEL_NAME.fullmatch(name) for name in names):
            raise ValueError(f"Set valid model names in {group}_MODELS or {group}_MODEL")
        if upstream_model is not None and (len(names) != 1 or not MODEL_NAME.fullmatch(upstream_model)):
            raise ValueError(f"{group}_UPSTREAM_MODEL needs one valid upstream model and one configured model name")
        return Route(
            path=path,
            models=names,
            keys=keys,
            rpm=number(f"{group}_QUOTA_RPM_PER_PROJECT", 0 if embedding else 15),
            rpd=number(f"{group}_QUOTA_RPD_PER_PROJECT", 0 if embedding else 500),
            embedding=embedding,
            upstream_model=upstream_model,
        )

    env = get("ENV", "dev").lower()
    if env not in {"dev", "prod"}:
        raise ValueError("ENV must be dev or prod")
    token = get("PROXY_LLM_KEY")
    if not token or not token.isascii() or any(ord(c) <= 32 or ord(c) >= 127 for c in token):
        raise ValueError("Set PROXY_LLM_KEY to a non-empty printable ASCII token without spaces")

    groups: dict[str, list[tuple[int, str]]] = {}
    for name in source:
        match = KEY_NAME.fullmatch(name)
        if match and (value := get(name)):
            groups.setdefault(match["group"], []).append((int(match["number"] or 0), value))

    def keys(group: str) -> tuple[str, ...]:
        return tuple(dict.fromkeys(value for _, value in sorted(groups.get(group, []))))

    gemini_keys = keys("GEMINI")
    routes = []
    if gemini_keys:
        names = get("GEMINI_MODELS", get("GEMINI_MODEL"))
        chat = get("LLM_MODEL", "gemini-3.5-flash-lite")
        ingest = get("INGEST_MODEL", "gemini-3.5-flash")
        routes.append(route("GEMINI", "/gemini", models(names or f"{chat},{ingest}"), gemini_keys))

    embedding_keys = keys("EMBEDDING_MODEL") or gemini_keys
    if embedding_keys:
        names = get("EMBEDDING_MODELS", get("EMBEDDING_MODEL", "gemini-embedding-2"))
        routes.append(route("EMBEDDING", "/gemini/embedding", models(names), embedding_keys, embedding=True))

    model_groups = groups.keys() - {"GEMINI", "EMBEDDING_MODEL"}
    if gemini_keys and (get("DECISION_MODEL") or get("DECISION_MODELS")):
        model_groups.add("DECISION_MODEL")
    for group in sorted(model_groups):
        prefix = group.removesuffix("_MODEL")
        path = f"/gemini/{prefix.lower().replace('_', '-')}"
        names = get(f"{prefix}_MODELS", get(group))
        group_keys = keys(group) or gemini_keys
        upstream = get(f"{prefix}_UPSTREAM_MODEL")
        routes.append(route(prefix, path, models(names), group_keys, upstream_model=model_id(upstream) if upstream else None))

    if not routes:
        raise ValueError("Set at least one Gemini provider key")
    return Config(
        env=env,
        host=get("HOST", "127.0.0.1"),
        port=number("PORT", 8001, 1, 65535),
        token=token,
        timeout=number("UPSTREAM_TIMEOUT_SECONDS", 180, 1),
        cooldown=number("QUOTA_COOLDOWN_SECONDS", 60, 1),
        routes=tuple(routes),
    )
