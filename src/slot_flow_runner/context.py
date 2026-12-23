"""3-tier context assembler & per-node byte ledger (Golden Altitude controller)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ContextBudget:
    """Hard deterministic ceilings to prevent silent prompt bloat."""

    contract_kb: float = 4.0
    max_bound_skills: int = 3
    total_static_kb: float = 20.0


@dataclass
class NodeContext:
    node_id: str
    base_text: str
    bound_items: list[dict[str, Any]] = field(default_factory=list)
    retrieved_items: list[dict[str, Any]] = field(default_factory=list)

    @property
    def base_bytes(self) -> int:
        return len(self.base_text.encode("utf-8"))

    @property
    def bound_bytes(self) -> int:
        return sum(int(item["bytes"]) for item in self.bound_items)

    @property
    def retrieved_bytes(self) -> int:
        return sum(int(item["bytes"]) for item in self.retrieved_items)

    @property
    def total_bytes(self) -> int:
        return self.base_bytes + self.bound_bytes + self.retrieved_bytes

    def render_system_prompt(self) -> str:
        parts = [self.base_text.strip()]
        if self.bound_items:
            parts.append("## Bound Capabilities\n" + "\n\n".join(item["text"].strip() for item in self.bound_items))
        if self.retrieved_items:
            parts.append("## Retrieved Slot Assets\n" + "\n\n".join(item["text"].strip() for item in self.retrieved_items))
        return "\n\n---\n\n".join(p for p in parts if p)

    def to_manifest_entry(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "context_bytes": {
                "base_bytes": self.base_bytes,
                "bound_bytes": self.bound_bytes,
                "retrieved_bytes": self.retrieved_bytes,
                "total_bytes": self.total_bytes,
            },
            "bound_ids": [item["id"] for item in self.bound_items],
            "retrieved_ids": [item["id"] for item in self.retrieved_items],
        }


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def assemble_node_context(
    node_id: str,
    contract_path: Path,
    bound_skill_paths: list[tuple[str, Path]],
    retrieved_snapshots: list[dict[str, Any]] | None = None,
) -> NodeContext:
    """Assemble strictly scoped 3-tier context for a single isolated node."""
    base_text = contract_path.read_text(encoding="utf-8")
    bound_items: list[dict[str, Any]] = []
    for skill_id, spath in bound_skill_paths:
        text = spath.read_text(encoding="utf-8")
        bound_items.append({
            "id": skill_id,
            "path": str(spath),
            "bytes": len(text.encode("utf-8")),
            "sha256": sha256_text(text),
            "text": text,
        })

    retrieved_items: list[dict[str, Any]] = []
    for snap in retrieved_snapshots or []:
        spath = Path(snap["snapshot_path"])
        text = spath.read_text(encoding="utf-8")
        retrieved_items.append({
            "id": snap["id"],
            "slot_id": snap["slot_id"],
            "path": str(spath),
            "bytes": len(text.encode("utf-8")),
            "sha256": sha256_text(text),
            "text": text,
        })

    return NodeContext(
        node_id=node_id,
        base_text=base_text,
        bound_items=bound_items,
        retrieved_items=retrieved_items,
    )


def write_node_manifests(run_dir: Path, contexts: list[NodeContext]) -> Path:
    """Persist auditable per-node byte breakdown into node-manifests.json."""
    out_path = run_dir / "node-manifests.json"
    payload = {
        "schema_version": 1,
        "run_id": run_dir.name,
        "nodes": [ctx.to_manifest_entry() for ctx in contexts],
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path
