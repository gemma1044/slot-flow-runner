# slot-flow-runner

> A zero-dependency Python reference runner for multi-step AI Agent workflows: **3-tier context assembly (Golden Altitude)**, **declarative slot resolution (Search -> Fit Judge)**, and **deterministic code gates**.

做多步 AI Agent 久了，最容易掉进两个对称的坑：
1. **要么把全仓库文档和上百条规则一股脑塞进每个 Prompt**，结果注意力互殴、规则越多越僵；
2. **要么把上下文砍得太干、只给几句口号**，结果模型靠脑补自由发挥、边界全漂。

`slot-flow-runner` 是这套工程思路的极简可运行参考实现（零第三方依赖，纯 Python 标准库，约 600 行核心代码），用来把三个关键原则落到代码里：

```mermaid
flowchart LR
  V["Deterministic Gate<br/>validator.py<br/>预算上限 / DAG / 工具权限 / 终审必经"] --> S["Slot Resolver<br/>slots.py<br/>Search -> Fit Judge -> SHA-256 快照"]
  S --> C["3-Tier Context Assembler<br/>context.py<br/>base + bound + retrieved 字节账本"]
  C --> R["Isolated Node Runner<br/>runner.py<br/>每节点独立干净上下文 -> node-manifests.json"]
```

## 核心设计（对应什么环节该锁死、什么环节该松绑）

| 环节 | 策略 | 在本仓的代码落点 |
|---|---|---|
| **上游边界 & 预算** | **硬锁死（代码门禁）** | `validator.py` 强制校验 `contract_kb <= 4KB`、`skills <= 3`、`total_static_kb <= 20KB` 与 DAG 无环，把“防止 Prompt 膨胀”交给确定性代码 |
| **中游执行节点** | **按需召回 + 留白松绑** | `slots.py` 通过声明式插槽按意图检索并经 Fit Judge 裁决（宁缺毋滥，绝不硬凑），只给当前节点刚好匹配决策半径的上下文 |
| **下游审校 & 终稿** | **物理隔离 + 必经门禁** | `runner.py` 让审校节点不继承写手思维链，只看成品；`validator.py` 强制文字类 Flow 的最后一个文字节点必须挂载 `human-polish` |
| **全程可观测** | **三层字节账本** | 每次运行自动落盘 `node-manifests.json`（`base_bytes` / `bound_bytes` / `retrieved_bytes`）和 `dynamic-plan.json`（录用/淘汰理由） |

## 1 分钟快速体验（无需 API Key）

```bash
# 1. 运行全部单元测试
python3 -m unittest discover -s tests -p "test_*.py" -v

# 2. 校验示例 Flow 的确定性门禁
PYTHONPATH=src python3 -m slot_flow_runner.runner validate \
  --flow examples/tech-post-flow/flow.json \
  --assets examples/assets

# 3. 零开销 Dry-Run（生成 dynamic-plan.json 与 node-manifests.json 字节账本）
PYTHONPATH=src python3 -m slot_flow_runner.runner run \
  --flow examples/tech-post-flow/flow.json \
  --assets examples/assets \
  --intent "Write an engineering post about agent context altitude and prompt constraints" \
  --run-dir ./runs/demo \
  --dry-run
```

如需接入真实模型（任意 OpenAI-compatible 接口）：

```bash
export OPENAI_API_KEY="your-key"
export OPENAI_BASE_URL="https://api.openai.com/v1"   # 可替换为任意兼容网关
PYTHONPATH=src python3 -m slot_flow_runner.runner run \
  --flow examples/tech-post-flow/flow.json \
  --assets examples/assets \
  --intent "聊聊多步 Agent 里上下文过多与过少的分水岭" \
  --run-dir ./runs/live-demo \
  --model gpt-4o-mini
```

## 目录结构

- `src/slot_flow_runner/context.py` — 三层上下文装配与 `node-manifests.json` 字节账本
- `src/slot_flow_runner/slots.py` — 声明式插槽检索、Fit Judge 裁决与 SHA-256 快照固化
- `src/slot_flow_runner/validator.py` — 确定性门禁校验器（预算上限、无环 DAG、工具最小权限、终审必经）
- `src/slot_flow_runner/runner.py` — 物理隔离多节点运行器与 CLI
- `examples/tech-post-flow/` — 完整 4 节点示范流程与示例资产
- `tests/test_runner.py` — 门禁拦截与端到端单测

## License

MIT
