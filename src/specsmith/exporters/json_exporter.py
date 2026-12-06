"""Stage 5 deterministic JSON exporter (stdout-clean and jq-safe)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel


def model_to_json_str(model: BaseModel, *, indent: int = 2) -> str:
    """Serialize any Pydantic v2 model into clean UTF-8 JSON."""
    return model.model_dump_json(indent=indent)


def export_json(model: BaseModel, output_path: Path, *, indent: int = 2) -> Path:
    """Write a Pydantic model to disk cleanly, creating parent directories as needed."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(model_to_json_str(model, indent=indent) + "\n", encoding="utf-8")
    return path
