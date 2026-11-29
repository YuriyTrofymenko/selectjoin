"""External projects whose models a project can reference but does not own."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from sqlglot import exp

from .api import Context, SelectJoinError, source
from .query import Query

_NAME = re.compile(r"[a-z][a-z0-9_]*")
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_RESOURCES = ("model", "seed", "snapshot")


@dataclass(frozen=True)
class External:
    """Where an imported unit lives in the project that owns it."""

    package: str
    type: str
    project: str
    name: str


def _read(path, label):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise SelectJoinError(f"{label} not found: {path}") from error
    except (OSError, ValueError) as error:
        raise SelectJoinError(f"Cannot read {label} {path}: {error}") from error


def _file(root, package, key, value):
    if not isinstance(value, str) or not value:
        raise SelectJoinError(f"Package '{package}' needs {key} = \"path/to/{key}.json\".")
    return (root / value).resolve()


def _dbt_units(root, package, settings):
    """Yield one tuple per dbt node: name, relation, column types, docs, owning project."""
    if set(settings) - {"type", "manifest", "catalog"}:
        raise SelectJoinError(f"dbt package '{package}' accepts type, manifest, and catalog.")
    manifest_path = _file(root, package, "manifest", settings.get("manifest"))
    manifest = _read(manifest_path, "dbt manifest")
    nodes = manifest.get("nodes") if isinstance(manifest, dict) else None
    if not isinstance(nodes, dict):
        raise SelectJoinError(f"{manifest_path} is not a dbt manifest.json (no 'nodes').")
    catalog = {}
    if "catalog" in settings:
        catalog_path = _file(root, package, "catalog", settings["catalog"])
        catalog = _read(catalog_path, "dbt catalog").get("nodes", {})
    owner = (manifest.get("metadata") or {}).get("project_name")
    for unique_id in sorted(nodes):
        node = nodes[unique_id]
        if node.get("resource_type") not in _RESOURCES:
            continue
        if owner and node.get("package_name") != owner:
            continue  # models of dbt packages the project installs, not its own
        if (node.get("config") or {}).get("materialized") == "ephemeral":
            continue  # no table to select from
        if node.get("version") is not None and node.get("version") != node.get("latest_version"):
            continue
        name = node.get("name")
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            continue
        relation = node.get("relation_name") or ".".join(
            part
            for part in (node.get("database"), node.get("schema"), node.get("alias") or name)
            if part
        )
        cataloged = (catalog.get(unique_id) or {}).get("columns") or {}
        if cataloged:
            ordered = sorted(cataloged.values(), key=lambda column: column.get("index") or 0)
            types = {column["name"]: column.get("type") for column in ordered}
        else:
            documented = node.get("columns") or {}
            types = {key: (value or {}).get("data_type") for key, value in documented.items()}
        # A partial schema would reject real columns, so use types only when all are known.
        schema = types if types and all(types.values()) else None
        docs = {
            key: value["description"]
            for key, value in (node.get("columns") or {}).items()
            if schema and key in schema and (value or {}).get("description", "").strip()
        }
        yield (
            name,
            relation,
            schema,
            node.get("description") or "",
            docs,
            owner or node["package_name"],
        )


def load_packages(project, config: dict, root: Path) -> dict[str, External]:
    """Register every unit of the configured packages as a source named package.unit."""
    packages = config.get("packages", {})
    if not isinstance(packages, dict):
        raise SelectJoinError("'packages' must contain named configuration tables.")
    externals = {}
    for package, settings in packages.items():
        if not _NAME.fullmatch(package):
            raise SelectJoinError(f"Invalid package name: {package!r}")
        if not isinstance(settings, dict) or settings.get("type") != "dbt":
            raise SelectJoinError(f"Package '{package}' needs type = \"dbt\".")
        manifest_path = _file(root, package, "manifest", settings.get("manifest"))
        count = 0
        for name, relation, schema, description, docs, owner in _dbt_units(root, package, settings):
            unit = f"{package}.{name}"
            try:
                physical = Context(unit, "source", project.dialect).table(relation, schema=schema)
            except Exception as error:
                raise SelectJoinError(
                    f"Package '{package}': cannot use dbt model '{name}' ({relation}): {error}"
                ) from error
            project._register(
                unit,
                source(
                    _builder(physical, schema, project.dialect),
                    description=description,
                    column_descriptions=docs,
                ),
                # Paths are shown relative to the project; the manifest may live outside it.
                path=root / "selectjoin.toml",
                layer="source",
            )
            externals[unit] = External(package, "dbt", owner, name)
            count += 1
        if not count:
            raise SelectJoinError(f"Package '{package}' has no models in {manifest_path}.")
    return externals


def _builder(physical, schema, dialect):
    def build():
        query = Query.from_(physical, dialect=dialect)
        if not schema:
            return query
        return query.select(*[exp.column(name, quoted=True) for name in schema])

    return build
