"""Stage 5 reproducible AuditManifest exporter."""

from __future__ import annotations

from pathlib import Path

from specsmith.core.schemas import AuditManifest
from specsmith.exporters.json_exporter import export_json


def export_audit_manifest(manifest: AuditManifest, output_path: Path) -> Path:
    """Write reproducible AuditManifest JSON to disk."""
    return export_json(manifest, output_path)
