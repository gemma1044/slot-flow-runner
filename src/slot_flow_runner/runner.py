"""Physically isolated multi-step runner with OpenAI-compatible LLM calls and zero-key --dry-run mode."""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

from .context import ContextBudget, NodeContext, assemble_node_context, write_node_manifests
from .slots import resolve_slots
from .validator import validate_flow


def call_openai_compatible(
    system_prompt: str,
    user_prompt: str,
    model: str,
    temperature: float = 0.3,
    max_tokens: int = 2048,
) -> tuple[str, dict[str, Any]]:
    """Call any OpenAI-compatible /chat/completions endpoint using stdlib urllib."""
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if not api_key:
        raise RuntimeError("Missing OPENAI_API_KEY environment variable (or pass --dry-run)")

    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    elapsed_s = round(time.monotonic() - t0, 2)
    content = data["choices"][0]["message"]["content"]
    usage = data.get("usage") or {}
    return content, {
        "model": model,
        "elapsed_s": elapsed_s,
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
    }


def _topo_sort(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {n["id"]: n for n in nodes}
    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()

    def _visit(nid: str) -> None:
        if nid in visited:
            return
        for dep in by_id[nid].get("depends_on") or []:
            _visit(dep)
        visited.add(nid)
        ordered.append(by_id[nid])

    for n in nodes:
        _visit(n["id"])
    return ordered


def run_flow(
    flow_path: Path,
    assets_root: Path,
    intent: str,
    run_dir: Path,
    model: str = "gpt-4o-mini",
    dry_run: bool = False,
    overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate -> resolve slots -> execute physically isolated nodes -> write audit manifests."""
    errors = validate_flow(flow_path, assets_root, budget=ContextBudget())
    if errors:
        raise ValueError("Deterministic gate failed:\n- " + "\n- ".join(errors))

    flow = json.loads(flow_path.read_text(encoding="utf-8"))
    run_dir.mkdir(parents=True, exist_ok=True)

    # 1. Resolve declarative slots across the flow
    all_slots: list[dict[str, Any]] = []
    slot_owner: dict[str, str] = {}
    for node in flow["nodes"]:
        for slot in node.get("slots") or []:
            all_slots.append(slot)
            slot_owner[slot["id"]] = node["id"]

    plan = resolve_slots(intent, all_slots, assets_root, run_dir, overrides=overrides)
    snaps_by_node: dict[str, list[dict[str, Any]]] = {}
    for sel in plan["selected"]:
        owner = slot_owner.get(sel["slot_id"])
        if owner:
            snaps_by_node.setdefault(owner, []).append(sel["snapshot"])

    # 2. Execute nodes in topological order with isolated context windows
    skills_dir = assets_root / "skills"
    outputs: dict[str, str] = {}
    contexts: list[NodeContext] = []
    node_states: dict[str, Any] = {}

    for node in _topo_sort(flow["nodes"]):
        nid = node["id"]
        bound_paths = [(sid, skills_dir / sid / "SKILL.md") for sid in (node.get("skills") or [])]
        ctx = assemble_node_context(
            node_id=nid,
            contract_path=flow_path.parent / node["contract"],
            bound_skill_paths=bound_paths,
            retrieved_snapshots=snaps_by_node.get(nid, []),
        )
        contexts.append(ctx)

        # Each node sees ONLY its declared upstream artifacts (no hidden conversation leakage)
        upstream_blocks = [
            f"### Upstream Artifact ({dep})\n{outputs[dep]}"
            for dep in (node.get("depends_on") or [])
            if dep in outputs
        ]
        user_prompt = f"User Intent:\n{intent}\n\n" + ("\n\n".join(upstream_blocks) if upstream_blocks else "")

        if dry_run:
            out_text = (
                f"[DRY-RUN:{nid}] phase={node['phase']} | "
                f"base={ctx.base_bytes}B bound={ctx.bound_bytes}B retrieved={ctx.retrieved_bytes}B"
            )
            meta = {"mode": "dry_run", "elapsed_s": 0.0}
        else:
            out_text, meta = call_openai_compatible(ctx.render_system_prompt(), user_prompt, model=model)

        outputs[nid] = out_text
        artifact_path = run_dir / f"{nid}.md"
        artifact_path.write_text(out_text + "\n", encoding="utf-8")
        node_states[nid] = {
            "status": "completed",
            "phase": node["phase"],
            "artifact": str(artifact_path),
            "context_bytes": ctx.to_manifest_entry()["context_bytes"],
            **meta,
        }

    manifest_path = write_node_manifests(run_dir, contexts)
    state = {
        "schema_version": 1,
        "workflow_id": flow["workflow_id"],
        "run_id": run_dir.name,
        "intent": intent,
        "dry_run": dry_run,
        "node_manifests": str(manifest_path),
        "dynamic_plan": str(run_dir / "dynamic-plan.json"),
        "nodes": node_states,
    }
    (run_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description="Slot Flow Runner CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Run deterministic gate checks on a flow.json")
    p_val.add_argument("--flow", type=Path, required=True)
    p_val.add_argument("--assets", type=Path, required=True)

    p_run = sub.add_parser("run", help="Run a flow with isolated 3-tier context & slot resolution")
    p_run.add_argument("--flow", type=Path, required=True)
    p_run.add_argument("--assets", type=Path, required=True)
    p_run.add_argument("--intent", required=True)
    p_run.add_argument("--run-dir", type=Path, required=True)
    p_run.add_argument("--model", default="gpt-4o-mini")
    p_run.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    if args.cmd == "validate":
        errs = validate_flow(args.flow.resolve(), args.assets.resolve())
        print(json.dumps({"valid": not errs, "errors": errs}, ensure_ascii=False, indent=2))
        return 0 if not errs else 1

    if args.cmd == "run":
        st = run_flow(
            flow_path=args.flow.resolve(),
            assets_root=args.assets.resolve(),
            intent=args.intent,
            run_dir=args.run_dir.resolve(),
            model=args.model,
            dry_run=args.dry_run,
        )
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
