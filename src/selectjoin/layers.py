"""Configurable use-case categories; they never impose a dependency order."""

import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from .api import SelectJoinError


@dataclass(frozen=True)
class Layer:
    name: str
    path: str
    prefix: str
    description: str


DEFAULT_LAYERS = {
    "staging": Layer(
        "staging", "staging", "stg_", "Clean, rename, cast, and deduplicate one object."
    ),
    "enrich": Layer(
        "enrich", "intermediate/enrich", "int_", "Add attributes from one input table."
    ),
    "combine": Layer("combine", "intermediate/combine", "int_", "Join or union input tables."),
    "features": Layer(
        "features", "intermediate/features", "int_", "Derive attributes from combined data."
    ),
    "marts": Layer("marts", "marts", "mart_", "Prepare outputs and aggregates for end users."),
}


def load_layers(config: dict) -> dict[str, Layer]:
    layers = dict(DEFAULT_LAYERS)
    overrides = config.get("layers", {})
    if not isinstance(overrides, dict):
        raise SelectJoinError("'layers' must contain named configuration tables.")
    for name, values in overrides.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or name == "source":
            raise SelectJoinError(f"Invalid model layer name: {name!r}")
        if not isinstance(values, dict) or set(values) - {"path", "prefix", "description"}:
            raise SelectJoinError(f"Layer '{name}' accepts path, prefix, and description.")
        base = layers.get(name, Layer(name, name, name + "_", "Custom model layer."))
        layer = replace(base, **values)
        parts = PurePosixPath(layer.path).parts if isinstance(layer.path, str) else ()
        if not parts or any(not part.isidentifier() or part.startswith("_") for part in parts):
            raise SelectJoinError(f"Layer '{name}' needs a project-relative Python folder path.")
        if (
            not isinstance(layer.prefix, str)
            or layer.prefix.startswith("_")
            or (layer.prefix and not layer.prefix.isidentifier())
        ):
            raise SelectJoinError(f"Layer '{name}' needs an identifier prefix or an empty prefix.")
        if not isinstance(layer.description, str):
            raise SelectJoinError(f"Layer '{name}' description must be text.")
        if len(layer.description.splitlines()) > 1:
            # 'selectjoin new' writes it as a one-line comment in the new model file.
            raise SelectJoinError(f"Layer '{name}' description must be a single line.")
        layers[name] = layer
    paths = [layer.path for layer in layers.values()]
    if len(paths) != len(set(paths)):
        raise SelectJoinError("Model layers must have distinct folder paths.")
    return layers


def layer_for_file(parts: tuple[str, ...], layers: dict[str, Layer]):
    for layer in sorted(
        layers.values(), key=lambda item: len(PurePosixPath(item.path).parts), reverse=True
    ):
        prefix = PurePosixPath(layer.path).parts
        if len(parts) > len(prefix) and parts[: len(prefix)] == prefix:
            return layer.name, parts[len(prefix) :]
    return None, parts
