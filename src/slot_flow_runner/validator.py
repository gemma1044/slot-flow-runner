"""Deterministic flow & context-budget gate validator.

Enforces hard structural constraints in code so LLM prompts stay clean and focused:
- DAG acyclicity and valid node dependencies
- Context budget ceilings (contract_kb, max_bound_skills, total_static_kb)
- Tool least-privilege allowlist
- Mandatory final polish gate on text-producing flows
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .context import ContextBudget

TEXT_WRITING_PHASES = {"write_draft", "write_opening", "translate_text"}
TEXT_OUTPUT_PHASES = TEXT_WRITING_PHASES | {"polish_copy", "review_voice", "review_evidence", "review_structure"}
KNOWN_TOOLS = {"web_search", "asset_search", "template_render", "queue_write", "file_read"}


def validate_flow(
    flow_path: Path,
    assets_root: Path,
    budget: ContextBudget | None = None,
    require_final_polish_skill: str | None = "human-polish",
) -> list[str]:
    """Validate a flow.json file and return a list of deterministic gate errors."""
    budget = budget or ContextBudget()
    data = json.loads(flow_path.read_text(encoding="utf-8"))
    errors: list[str] = []

    for req in ("workflow_id", "name", "nodes"):
        if not data.get(req):
            errors.append(f"Missing required field: {req}")

    nodes: list[dict[str, Any]] = data.get("nodes") or []
    node_ids = [n.get("id") for n in nodes if isinstance(n, dict) and n.get("id")]
    if len(node_ids) != len(nodes) or len(node_ids) != len(set(node_ids)):
        errors.append("Node IDs must be non-empty and unique")
    known_nodes = set(node_ids)

    skills_dir = assets_root / "skills"
    known_skills = {p.parent.name for p in skills_dir.glob("*/SKILL.md")} if skills_dir.is_dir() else set()

    graph: dict[str, list[str]] = {}
    for node in nodes:
        nid = str(node.get("id", "<unknown>"))
        if not node.get("name") or not node.get("phase"):
            errors.append(f"Node '{nid}' missing name or phase")

        # 1. Contract file + size ceiling
        contract_rel = node.get("contract")
        static_bytes = 0
        if not contract_rel:
            errors.append(f"Node '{nid}' missing contract")
        else:
            cpath = (flow_path.parent / contract_rel).resolve()
            if not cpath.is_file():
                errors.append(f"Node '{nid}' contract not found: {contract_rel}")
            else:
                c_bytes = cpath.stat().st_size
                static_bytes += c_bytes
                if c_bytes / 1024.0 > budget.contract_kb:
                    errors.append(
                        f"Node '{nid}' contract exceeds {budget.contract_kb:.1f}KB ceiling ({c_bytes / 1024.0:.2f}KB)"
                    )

        # 2. Bound skills count + existence + total static byte ceiling
        bound_skills = node.get("skills") or []
        if len(bound_skills) > budget.max_bound_skills:
            errors.append(
                f"Node '{nid}' binds {len(bound_skills)} skills (hard limit: {budget.max_bound_skills}; move extras to slots)"
            )
        for sid in bound_skills:
            if sid not in known_skills:
                errors.append(f"Node '{nid}' references unknown skill: '{sid}'")
            else:
                static_bytes += (skills_dir / sid / "SKILL.md").stat().st_size

        if static_bytes / 1024.0 > budget.total_static_kb:
            errors.append(
                f"Node '{nid}' static context exceeds {budget.total_static_kb:.1f}KB ceiling ({static_bytes / 1024.0:.2f}KB)"
            )

        # 3. Tool least-privilege check
        for tool in node.get("allowed_tools") or []:
            if tool not in KNOWN_TOOLS:
                errors.append(f"Node '{nid}' references unregistered tool: '{tool}'")

        # 4. Dependency validation
        deps = node.get("depends_on") or []
        for dep in deps:
            if dep not in known_nodes:
                errors.append(f"Node '{nid}' depends on unknown node: '{dep}'")
        graph[nid] = [d for d in deps if d in known_nodes]

    # 5. Cycle detection
    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(curr: str) -> None:
        if curr in visiting:
            errors.append(f"Dependency cycle detected at node '{curr}'")
            return
        if curr in visited:
            return
        visiting.add(curr)
        for dep in graph.get(curr, []):
            _dfs(dep)
        visiting.remove(curr)
        visited.add(curr)

    for nid in graph:
        _dfs(nid)

    # 6. Mandatory final polish gate for text-producing flows
    if require_final_polish_skill and any(n.get("phase") in TEXT_WRITING_PHASES for n in nodes):
        text_nodes = [n for n in nodes if n.get("phase") in TEXT_OUTPUT_PHASES]
        last_text = text_nodes[-1] if text_nodes else None
        if not last_text or require_final_polish_skill not in (last_text.get("skills") or []):
            last_id = last_text.get("id") if last_text else "<none>"
            errors.append(
                f"Text-producing flow must bind '{require_final_polish_skill}' on its final text node (currently '{last_id}')"
            )

    return list(dict.fromkeys(errors))
