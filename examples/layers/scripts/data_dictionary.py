"""Write a Markdown data dictionary: every model, its grain, and its columns."""


def run(project, layer: str = "", output: str = "target/data_dictionary.md"):
    """Options: --layer limits it to one layer; --output chooses the file."""
    models = project.models(layer=layer or None)
    lines = ["# Data dictionary", ""]
    for model in models:
        notes = model.column_descriptions or {}
        lines += [f"## {model.name}", ""]
        if model.description:
            lines += [model.description, ""]
        lines += [
            f"Layer: {model.layer}. Grain: {', '.join(model.grain) or 'not declared'}.",
            "",
            "| Column | Type | Description |",
            "| --- | --- | --- |",
            *[
                f"| {name} | {kind} | {notes.get(name, '')} |"
                for name, kind in model.columns.items()
            ],
            "",
        ]
    target = project.root / output
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {output}: {len(models)} models")
