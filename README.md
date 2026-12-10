# SmartWorkmate

SmartWorkmate 在独立 Git 工作区中执行任务和验收检查。锁定 `--FIN--` 时，系统记录验收规范和受保护路径的哈希。执行与检查过程中发现受保护内容被改动时，会拦截该轮结果。检查失败后，执行器收到反例并在尝试次数上限内返修。

## 5 分钟上手

准备 Git 和 uv。在含有至少一个提交的 SmartWorkmate 仓库根目录运行以下命令。Windows 可使用 Git Bash。

```bash
uv sync --locked
uv run --locked smartworkmate doctor
uv run --locked smartworkmate serve
```

1. 打开 `http://127.0.0.1:8000`。在空任务页选择「运行实操演示」，或从「高级工具」进入同一演示。
2. 演示在独立工作区先失败再返修，第 2 次通过后选择「查看证明」。展开「查看技术细节」可查看提交 SHA、检查结果和 `.lvf` 原文。
3. 在证明抽屉中选择「清理工作区」并确认。Git 保留任务分支，证明会显示为已过期。

「新建任务」可从目标生成验收条件，也可在工作室调整条件和执行方式。普通任务至少需要一条验收条件才能锁定并执行，也可先关闭锁定来保存草稿。展开「查看技术细节」可编辑 ASL 源码并查看编译预览。锁定后，需先解锁才能编辑任务。

`doctor` 会显示本机工具的版本、状态和配置指引。内置演示随包提供。向 Multica 派发任务前，需配置有权访问任务检出目录的 `SWM_MULTICA_ASSIGNEE_ID`。控制中心默认只监听回环地址，请在可信本地环境中运行任务与验收命令。

## 架构

```text
React 控制中心（包内静态文件） ← REST / SSE → FastAPI
                                              │
smartworkmate CLI ────────────────────────────┤
                                              ▼
                                      任务服务与本地状态
                                              │
              冻结 --FIN-- → 隔离工作区 → ExecutionBackend
                                              │
                         ASL 与 SuiteSpec ← 候选提交
                                    │
                   失败 → 有界返修   └→ 通过 → .lvf + .proof.json
```

证明绑定任务工作区的 Git 提交和干净状态。服务读取证明时会重新校验签名与工作区状态。提交变化、工作区有未提交改动或工作区被卸载时，证明会过期。任务状态和证明存放在 Git 元数据目录的 `smartworkmate/` 下。

## 开发与验收

```bash
uv run --locked pytest
```

若修改了控制中心，在仓库根目录用 Node.js 22.13+ 重建包内静态文件。

```bash
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

独立运行已有任务 Markdown 中的 `## 交付验收` 段落，可使用 `uv run --locked smartworkmate-acceptance path/to/task.md`。以下最小示例可直接运行。

```bash
mkdir -p artifacts
cat > artifacts/smoke.asl <<'ASL'
using python;
test math.isqrt as isqrt;
given {}
expect { isqrt(25) == 5; }
ASL
uv run --locked smartworkmate-acceptance --asl-file artifacts/smoke.asl --output-dir artifacts
```

独立命令将判决写到 `artifacts/smoke.lvf`。需要绑定 Git 提交的双文件证明时，可从控制中心执行任务，或使用 `smartworkmate task freeze` 与 `smartworkmate task run`。
