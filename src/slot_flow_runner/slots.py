"""Declarative Slot Resolver: search -> Fit Judge -> materialized SHA-256 snapshots."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from .context import sha256_text


def _tokenize(text: str) -> list[str]:
    lowered = text.lower()
    en = re.findall(r"[a-z0-9][a-z0-9_-]*", lowered)
    zh = re.findall(r"[\u4e00-\u9fff]{2,}", lowered)
    return list(dict.fromkeys(en + zh))


def discover_assets(assets_root: Path) -> list[dict[str, Any]]:
    """Index markdown skills and JSON templates under assets_root."""
    docs: list[dict[str, Any]] = []
    for sp in sorted((assets_root / "skills").glob("*/SKILL.md")):
        raw = sp.read_text(encoding="utf-8")
        first_line = next((ln.lstrip("# ").strip() for ln in raw.splitlines() if ln.strip() and not ln.startswith("---")), sp.parent.name)
        docs.append({
            "id": sp.parent.name,
            "kind": "skill",
            "title": first_line[:80],
            "summary": raw[:600],
            "path": str(sp),
        })
    for tp in sorted((assets_root / "templates").glob("*/template.json")):
        meta = json.loads(tp.read_text(encoding="utf-8"))
        tid = str(meta.get("id") or tp.parent.name)
        docs.append({
            "id": tid,
            "kind": "template",
            "title": str(meta.get("purpose") or tid)[:80],
            "summary": json.dumps(meta, ensure_ascii=False)[:600],
            "path": str(tp),
        })
    return docs


def search_assets(assets_root: Path, query: str, kind: str | None = None, top_k: int = 5) -> list[dict[str, Any]]:
    """Lightweight lexical recall over local skills and templates."""
    q_tokens = _tokenize(query)
    scored: list[tuple[float, dict[str, Any]]] = []
    for doc in discover_assets(assets_root):
        if kind and doc["kind"] != kind:
            continue
        hay = f"{doc['id']} {doc['title']} {doc['summary']}".lower()
        title_hay = f"{doc['id']} {doc['title']}".lower()
        score = 0.0
        for tok in q_tokens:
            if tok in title_hay:
                score += 0.30
            elif tok in hay:
                score += 0.12
        if score > 0:
            item = dict(doc)
            item["score"] = round(min(score, 1.0), 3)
            scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    return [item for _, item in scored[:top_k]]


def materialize_snapshot(doc: dict[str, Any], slot_id: str, run_dir: Path) -> dict[str, Any]:
    """Freeze a selected asset into run_dir/retrieved/ with SHA-256."""
    ret_dir = run_dir / "retrieved"
    ret_dir.mkdir(parents=True, exist_ok=True)
    safe_slot = re.sub(r"[^a-zA-Z0-9_-]+", "_", slot_id).strip("_") or "slot"
    safe_id = re.sub(r"[^a-zA-Z0-9._-]+", "_", doc["id"]).strip("._") or "asset"
    snap_path = ret_dir / f"{safe_slot}__{safe_id}.md"
    raw = Path(doc["path"]).read_text(encoding="utf-8")
    snap_path.write_text(raw, encoding="utf-8")
    return {
        "slot_id": slot_id,
        "id": doc["id"],
        "kind": doc["kind"],
        "source_path": doc["path"],
        "snapshot_path": str(snap_path),
        "bytes": len(raw.encode("utf-8")),
        "sha256": sha256_text(raw),
    }


def default_fit_judge(intent: str, slot: dict[str, Any], candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministic fallback Fit Judge: accept only candidates above threshold; prefer empty slot over forced mismatch."""
    threshold = float(slot.get("min_score", 0.25))
    max_select = int(slot.get("max_select", 1))
    selected: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for cand in candidates:
        if len(selected) < max_select and float(cand.get("score", 0.0)) >= threshold:
            selected.append({
                "slot_id": slot["id"],
                "id": cand["id"],
                "reason": f"Matched intent above threshold ({cand['score']} >= {threshold})",
            })
        else:
            rejected.append({
                "slot_id": slot["id"],
                "id": cand["id"],
                "reason": "Below fit threshold or slot capacity reached (reject rather than force-stuff)",
            })
    return selected, rejected


def resolve_slots(
    intent: str,
    slots: list[dict[str, Any]],
    assets_root: Path,
    run_dir: Path,
    overrides: dict[str, str] | None = None,
    judge_fn: Callable[[str, dict[str, Any], list[dict[str, Any]]], tuple[list[dict[str, Any]], list[dict[str, Any]]]] | None = None,
) -> dict[str, Any]:
    """Resolve declarative slots into frozen snapshots + auditable dynamic-plan.json."""
    overrides = overrides or {}
    judge = judge_fn or default_fit_judge
    pool_by_id = {d["id"]: d for d in discover_assets(assets_root)}

    selected: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    slot_misses: list[str] = []

    for slot in slots:
        sid = slot["id"]
        if sid in overrides and overrides[sid]:
            ov_id = overrides[sid]
            doc = pool_by_id.get(ov_id)
            if not doc:
                raise ValueError(f"Override asset '{ov_id}' for slot '{sid}' not found")
            snap = materialize_snapshot(doc, sid, run_dir)
            selected.append({"slot_id": sid, "id": ov_id, "reason": "Explicit user override", "snapshot": snap})
            continue

        cands = search_assets(assets_root, query=slot.get("query") or intent, kind=slot.get("kind"), top_k=int(slot.get("top_k", 5)))
        picked, dropped = judge(intent, slot, cands)
        rejected.extend(dropped)
        if not picked:
            slot_misses.append(sid)
            continue
        for item in picked:
            doc = pool_by_id.get(item["id"])
            if not doc:
                continue
            snap = materialize_snapshot(doc, sid, run_dir)
            selected.append({
                "slot_id": sid,
                "id": doc["id"],
                "reason": item.get("reason", ""),
                "snapshot": snap,
            })

    plan = {
        "schema_version": 1,
        "run_id": run_dir.name,
        "intent": intent,
        "selected": selected,
        "rejected": rejected,
        "slot_misses": slot_misses,
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "dynamic-plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return plan
