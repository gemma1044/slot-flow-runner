"""Unit tests for slot-flow-runner deterministic gates, 3-tier context ledger, and slot resolution."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from slot_flow_runner.context import ContextBudget
from slot_flow_runner.runner import run_flow
from slot_flow_runner.validator import validate_flow


class SlotFlowRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.flow_path = ROOT / "examples" / "tech-post-flow" / "flow.json"
        self.assets_root = ROOT / "examples" / "assets"

    def test_example_flow_passes_deterministic_gates(self) -> None:
        errors = validate_flow(self.flow_path, self.assets_root)
        self.assertEqual(errors, [])

    def test_budget_ceiling_rejects_oversized_contract(self) -> None:
        tight_budget = ContextBudget(contract_kb=0.05)
        errors = validate_flow(self.flow_path, self.assets_root, budget=tight_budget)
        self.assertTrue(any("exceeds" in e for e in errors))

    def test_missing_final_polish_skill_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            (tdir / "contracts").mkdir()
            (tdir / "contracts" / "w.md").write_text("# Writer\nDraft text.\n", encoding="utf-8")
            bad_flow = tdir / "flow.json"
            bad_flow.write_text(json.dumps({
                "workflow_id": "bad",
                "name": "Missing Polish",
                "nodes": [
                    {"id": "writer", "name": "Writer", "phase": "write_draft", "contract": "contracts/w.md", "depends_on": [], "skills": []}
                ],
            }), encoding="utf-8")
            errors = validate_flow(bad_flow, self.assets_root)
            self.assertTrue(any("human-polish" in e for e in errors))

    def test_dry_run_produces_manifests_and_dynamic_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "demo-run"
            state = run_flow(
                flow_path=self.flow_path,
                assets_root=self.assets_root,
                intent="Write an engineering post about agent context altitude and prompt constraints",
                run_dir=run_dir,
                dry_run=True,
            )
            self.assertEqual(list(state["nodes"].keys()), ["planner", "writer", "isolated_reviewer", "human_polish"])
            manifests = json.loads((run_dir / "node-manifests.json").read_text(encoding="utf-8"))
            by_id = {n["node_id"]: n for n in manifests["nodes"]}
            # Writer dynamically retrieved assets via slots without bloating planner/reviewer
            self.assertGreater(by_id["writer"]["context_bytes"]["retrieved_bytes"], 0)
            self.assertEqual(by_id["planner"]["context_bytes"]["retrieved_bytes"], 0)
            self.assertIn("human-polish", by_id["human_polish"]["bound_ids"])
            plan = json.loads((run_dir / "dynamic-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(len(plan["selected"]), 2)


if __name__ == "__main__":
    unittest.main()
