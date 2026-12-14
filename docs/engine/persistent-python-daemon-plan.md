# 中期架构演进方案：常驻 Python 守护进程与多会话多路复用设计

本文针对全量架构审计中识别的 **高危缺陷三（单轮冷启动 `spawn` 开销、主线程流式同步写盘风暴、主从双份记忆分裂）**，给出可直接排期落地的常驻 Python 守护进程架构改造方案。

> [!TIP]
> **实施状态：M13 三阶段平滑迁移已全部落地并通过全量单测验收！**
> - **Phase 1（已落地）**：`src/main/stream-throttle.ts` 双层流式节流（`40ms` UI 合并 + `400ms` 磁盘原子落盘）+ `SessionStateManager` 切换源资料目录保留记忆与技能并注入系统通知；
> - **Phase 2（已落地）**：`runtime/daemon.py` 多会话 `SessionActor` 多路复用、`asyncio.Future` 门禁零线程唤醒、共享 `httpx.AsyncClient` 连接池、会话级子进程定向整树回收与空闲 LRU / RapidOCR 内存释放（同时 100% 保留 `runtime/main.py --ipc` 兼容模式）；
> - **Phase 3（已落地）**：`src/main/daemon-supervisor.ts` 后台静默预热、心跳与高内存无感滚动重启、指数退避崩溃自愈 + 熔断保护，默认启用常驻守护模式并支持 `MAYI_RUNTIME_MODE=oneshot` 一键回退。

> [!IMPORTANT]
> **前置边界说明**
> - **高危缺陷一（`run_python` 解释器自由度）**：保持现状，不做权限阉割，确保大模型编写复杂统计、校验与矢量绘图脚本的灵活性。
> - **高危缺陷二（孤儿孙子进程泄漏与测页锁文件）**：**已在 M12 完成代码落地与单测闭环**（`killProcessTree` 整树强杀、`before-quit` / 热更新前全量回收、`measure_real_page_count` 隔离临时副本无锁测页、`ask_user_gate` 异步线程卸载）。这些基础设施将直接复用于本常驻守护进程方案的子进程监管层。

---

## 一、现状瓶颈量化诊断

当前 Electron 宿主（`src/main/runtime-bridge.ts`）与 Python 薄内核（`runtime/main.py`）采用 **“一轮对话 = 一次独立进程冷启动（One-Turn-One-Process）”** 模式，在复杂标书与多轮交互场景下存在三大结构性损耗：

| 痛点维度 | 现状代码定位 | 实测损耗与隐患 |
| :--- | :--- | :--- |
| **1. 每轮对话重型冷启动** | `runtime-bridge.ts` `runTurn()` 每次调用 `spawn(pythonExe, ['runtime/main.py', '--ipc'])` | 每发一句话（哪怕只回复“好的，继续”）都要重新拉起解释器并导入 `agentscope`、`httpx`、`pydantic`、`openpyxl`、`python-docx`、`pypdfium2`、`onnxruntime` 等重型模块，**空载冷启动耗时 `1.5s ~ 6.0s`**（在开启 Windows 11 智能应用控制的机器上，首次扫描 DLL 耗时更明显），且无法跨轮次复用 TLS 连接池与 OCR ONNX 推理会话。 |
| **2. 主线程流式同步落盘风暴** | `runtime-bridge.ts` 收到每帧 `delta` 都执行 `store.upsertMessage()` $\rightarrow$ `readFileSync` + `JSON.stringify` + `writeFileSync` | 单轮生成 5,000 字回复会收到 `250 ~ 500` 个 `delta` 分片，触发数百次对整份 `messages/<sessionId>.json` 的**主线程同步阻塞磁盘读写**；会话历史越长，UI 滚动与窗口响应掉帧越严重。 |
| **3. 主从双份记忆分裂（Split-Brain）** | Electron 存 `messages/<id>.json`（纯文本）vs Python 存 `.workspace/.state/checkpoint.json`（完整工具链状态） | ① Python 重启靠磁盘读 `checkpoint.json`，而 Electron 每轮又切最后 16 条纯文本 `history` 传给 Python；<br/>② `SessionStateManager.load()` 一旦检测到 `source_directory` 改变便直接 `return None` 丢弃整份 `checkpoint.json`，导致已加载的 `SKILL.md` 规程、五步看板上下文与历史工具输出瞬间清零。 |

---

## 二、架构拓扑选型：单会话常驻 vs 全局常驻守护进程

用户提出两种备选演进方向：**方案 A（单会话一常驻进程 Per-Session Worker）** 与 **方案 B（全局单常驻守护进程 + 会话级异步 Actor 隔离）**。两者结合本工程实际负载对比如下：

| 对比维度 | 方案 A：单会话常驻进程（Per-Session Worker） | 方案 B（推荐）：全局单常驻守护进程 + 会话 Actor + 受控短子进程 |
| :--- | :--- | :--- |
| **进程拓扑** | 每个打开的会话各驻留 1 个 `python.exe` | 全局仅驻留 **1 个** `python.exe` 主守护进程；仅 `run_python` 与 Word COM 测页按需派生短生命周期子进程 |
| **内存账本（以开启 5 个会话计）** | $5 \times (\text{基础 } 160\text{MB} + \text{OCR } 120\text{MB}) \approx \mathbf{1.4\text{GB}}$ | $1 \times (\text{基础 } 160\text{MB} + \text{共享 OCR } 120\text{MB}) + 5 \times \text{会话记忆 } 6\text{MB} \approx \mathbf{310\text{MB}}$（**节省约 1.1GB 内存**） |
| **首轮/次轮响应延迟** | 首次打开某会话仍需冷启动 `2~5s`；同会话次轮 `<80ms` | 应用启动即后台静默预热（Pre-warm），**任何新老会话首轮均 `<80ms` 瞬时响应** |
| **连接池与本地模型共享** | 各会话各自建立 HTTPS 连接池与 RapidOCR 实例，无法共享 | 全局共享 `httpx.AsyncClient` 连接池（免每轮 TLS 握手 `200~400ms`）与单例 `RapidOCR` ONNX 引擎 |
| **单会话“停止任务”隔离性** | 直接 `killProcessTree` 杀该会话 Worker，下次发消息需重新冷启动 | 向守护进程发 `turn.cancel(sessionId)` $\rightarrow$ 触发该会话 `asyncio.Task.cancel()` 并仅强杀该会话登记的子脚本 PID，**0ms 恢复待命、无需重启守护进程** |
| **故障爆炸半径与防护** | 单会话崩溃不影响其他会话 | 主控层为纯异步网络 I/O（极稳）；易崩/高内存操作（`run_python`、Word COM）仍在独立短子进程中运行；外加 `DaemonSupervisor` 崩溃秒级自愈重拉起 |

### 选型结论

推荐采用 **方案 B（混合分层常驻拓扑）**：
1. **控制面全局常驻单一守护进程（`RuntimeDaemon`）**：承载所有会话的 `BoundedReActAgent` 推理编排、门禁协程挂起、文件/检索原子工具、HTTPS 连接池与 RapidOCR 共享单例。
2. **会话面内存级 `SessionActor` 严格隔离**：每个 `sessionId` 拥有独立的数据结构（`workspace_dir`、`source_dir`、`InMemoryMemory`、`current_task`、`pending_gates`、`spawned_pids`），绝不使用任何进程级全局可变状态。
3. **重算力/外部脚本面维持短子进程隔离**：`PythonExecTool.run_python` 与 `measure_real_page_count` 继续使用独立子进程执行，并将其 PID 注册到所属 `SessionActor.spawned_pids` 下，兼顾全局低内存与单会话强隔离。

```mermaid
flowchart LR
    subgraph Electron["Electron 主进程 (src/main)"]
        UI["渲染层双栏工作台"]
        Bridge["PythonRuntimeBridge<br/>(UI 40ms 合并 + 磁盘 400ms 异步节流)"]
        Sup["DaemonSupervisor<br/>(预热 / 心跳探活 / 指数退避自愈)"]
        UI <-->|"IPC"| Bridge
        Bridge <--> Sup
    end

    subgraph Daemon["全局常驻 Python 守护进程 (runtime/daemon.py)"]
        Router["NDJSON-RPC 多路复用路由器<br/>(stdin Reader / stdout Writer Lock)"]
        Pool["全局共享资源池<br/>• httpx.AsyncClient 连接池<br/>• RapidOCR ONNX 懒加载单例"]
        ActorA["SessionActor (会话 A)<br/>• InMemoryMemory<br/>• Task / Gate Futures<br/>• spawned_pids: Set[int]"]
        ActorB["SessionActor (会话 B)<br/>• InMemoryMemory<br/>• Idle LRU Timer"]
        Router <--> ActorA
        Router <--> ActorB
        ActorA --> Pool
        ActorB --> Pool
    end

    subgraph Ephemeral["受控短生命周期子进程（按需拉起，任务完即焚）"]
        SubPy["run_python 脚本子进程"]
        SubWord["隔离副本 Word COM 测页进程"]
    end

    Sup <-->|"单条长驻 UTF-8 NDJSON 双向管道"| Router
    ActorA -->|"登记 PID / 超时或取消时整树强杀"| SubPy
    ActorA -->|"无锁临时副本测页"| SubWord
```

---

## 三、多路复用双向 NDJSON-RPC 通信协议规范

保留单条 `stdin / stdout` 匿名管道零端口占用的极简优势（不监听本地 TCP 端口，彻底规避客户机防火墙弹窗与端口冲突），在帧结构上引入 `sessionId` 与 `turnId` 实现多会话并发复用。

### 3.1 宿主 $\rightarrow$ Python 守护进程（请求/控制帧）

```jsonc
// 1. 发起一轮对话推理（无需再传 16 条 history 文本，仅在冷恢复兜底时可选携带）
{
  "op": "turn.start",
  "reqId": "req_01",
  "sessionId": "sess_a81f",
  "turnId": "turn_9012",
  "workspace": "D:/.../.mayi-plus-data/workspaces/sess_a81f",
  "sourceDirectory": "D:/Desktop/shizu/6.10（山水）延锋地块",
  "prompt": "请根据招标文件完成第一章与第二章初稿",
  "config": {
    "api_key": "sk-...",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-chat",
    "reasoning_model": "deepseek-reasoner",
    "vision_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "vision_api_key": "sk-...",
    "vision_model": "qwen3-vl-plus",
    "auto_approve_gates": false
  }
}

// 2. 用户响应门禁卡片（精准唤醒该会话挂起的 asyncio.Future，零线程阻塞）
{
  "op": "gate.respond",
  "sessionId": "sess_a81f",
  "turnId": "turn_9012",
  "gateId": "7d89c2...",
  "approved": true,
  "feedback": "我已在右侧微调了第3章工期节点，请按最新文件继续"
}

// 3. 单会话软中断取消（仅取消该会话协程并整树强杀该会话名下子脚本，守护进程保持存活）
{ "op": "turn.cancel", "sessionId": "sess_a81f", "turnId": "turn_9012" }

// 4. 会话删除或手动卸载内存缓存
{ "op": "session.evict", "sessionId": "sess_a81f" }

// 5. 心跳探活与优雅停机（用于应用退出或 updater:quitAndInstall）
{ "op": "daemon.ping", "reqId": "hb_102" }
{ "op": "daemon.shutdown", "reqId": "bye_01" }
```

### 3.2 Python 守护进程 $\rightarrow$ 宿主（响应/流式事件帧）

```jsonc
// 1. 守护进程启动就绪握手（应用启动后预热完成）
{ "op": "daemon.ready", "pid": 21840, "pythonVersion": "3.11.9", "protocolVersion": 2 }

// 2. 心跳回执（携带当前活跃会话数与驻留内存 RSS，便于宿主监控内存水位）
{ "op": "daemon.pong", "reqId": "hb_102", "activeTurns": 1, "cachedSessions": 3, "rssMb": 268.4 }

// 3. 会话流式事件包（内层 event 100% 兼容现有 handleEventFrame 的 delta/tool/steps/gate/activity/workspace_changed）
{
  "op": "turn.event",
  "sessionId": "sess_a81f",
  "turnId": "turn_9012",
  "event": { "type": "delta", "text": "正在核对工期约束..." }
}

// 4. 轮次正常结束 / 取消结束 / 异常失败终态帧（替代原先依赖 child.on('close') 判断轮次结束）
{ "op": "turn.completed", "sessionId": "sess_a81f", "turnId": "turn_9012", "status": "ok" }
{ "op": "turn.completed", "sessionId": "sess_a81f", "turnId": "turn_9012", "status": "cancelled" }
{ "op": "turn.failed", "sessionId": "sess_a81f", "turnId": "turn_9012", "errorType": "AuthenticationError", "message": "API Key 无效" }
```

---

## 四、四大核心子系统设计细节

### 4.1 Python 侧：`RuntimeDaemon` 与 `SessionActor` 无污染并发设计

新增 `runtime/daemon.py`，将当前 `runtime/main.py` 的单次调用升级为常驻 `asyncio` 事件循环服务，同时**保留 `runtime/main.py --ipc` 单轮模式不删**，确保 CLI 独立脚本与回归单测 100% 兼容：

1. **严禁修改进程级全局工作目录与环境变量**：
   - 守护进程全程固定 `cwd = PROJECT_ROOT`，绝不调用 `os.chdir()`；
   - 经代码核查，现有 `WorkspaceFsTool`、`DocIngestTool`、`PythonExecTool`、`SubagentDispatchTool`、`HumanInteractionTool` 均已通过构造函数显式绑定 `workspace_dir: Path` 与 `source_dir: Path`，天然具备多会话并发安全性。
   - 模型客户端（`OpenAIChatModel`）均通过显式传参 `api_key=...`、`client_kwargs={"base_url": ...}` 实例化，不依赖 `os.environ["OPENAI_API_KEY"]`。
2. **`SessionActor` 状态封装与毫秒级软取消**：
   ```python
   class SessionActor:
       """维护单个工作台会话的内存态记忆、活动推理任务、门禁 Future 字典与派生子进程表。"""
       session_id: str
       workspace_dir: Path
       source_dir: str
       memory: InMemoryMemory | None = None
       loaded_skills: list[str]
       cognitive_steps: list[dict[str, str]]
       session_lock: asyncio.Lock                 # 同一会话串行执行轮次，不同会话完全并行
       current_turn_id: str | None = None
       current_task: asyncio.Task[None] | None = None
       pending_gates: dict[str, asyncio.Future[dict[str, Any]]]
       active_subprocesses: set[subprocess.Popen[Any]]
       last_active_ts: float
   ```
   - **门禁零线程挂起**：在常驻模式下，`wait_gate_response(gate_id)` 直接是异步协程 `await future`（存入 `actor.pending_gates[gate_id]`）；当 `stdin` 协程读到 `gate.respond` 帧时，调用 `future.set_result(frame)` 即刻唤醒推理协程，无需任何后台阻塞线程。
   - **定向软中断（`turn.cancel`）**：收到某会话的取消指令时：
     1. 先将该会话 `pending_gates` 中未决的 Future 置为 `CancelledError`；
     2. 遍历 `actor.active_subprocesses`（由 `PythonExecTool` 启动子脚本时注册、结束时注销），逐一调用 `terminate_process_tree(proc)` 整树强杀；
     3. 调用 `actor.current_task.cancel()`，在 `finally` 块中执行 `reconcile_interrupted_tools(actor.memory)` 并原子保存 `checkpoint.json`，最后向宿主发送 `turn.completed(status="cancelled")`。其他并行会话丝毫不受影响！
3. **全局共享资源池与 LRU 内存淘汰**：
   - **HTTPS 连接池共享**：按 `(base_url, sha256(api_key)[:12])` 缓存底层 `httpx.AsyncClient(limits=Limits(max_keepalive_connections=10, keepalive_expiry=60))` 注入 `OpenAIChatModel`，消除每轮重复 TCP + TLS 握手开销。
   - **RapidOCR 按需单例**：`packages/doc_engine/parser.py` 中的 OCR 引擎改为全局懒加载单例；若连续 `10 分钟` 无任何 OCR 任务，后台定时协程主动释放该单例引用并触发 `gc.collect()`，把 `~120MB` 峰值内存归还操作系统。
   - **空闲会话 LRU 休眠驱逐**：后台每 `60s` 巡检一次 `actors` 字典；对处于非运行态且空闲超过 `30 分钟`（或缓存会话数超过 `8 个` 时的最久未用会话），在确认 `checkpoint.json` 已落盘后将 `actor.memory = None` 释放内存。用户再次在该老会话发消息时，从 `checkpoint.json` 热恢复仅需 `<15ms`。

### 4.2 Electron 侧：`DaemonSupervisor` 自愈监管与流式 I/O 双层节流

在 `src/main/` 下新增 `daemon-supervisor.ts` 并重构 `runtime-bridge.ts`：

1. **后台静默预热与崩溃指数退避自愈（`DaemonSupervisor`）**：
   - `app.whenReady()` 后异步非阻塞调用 `supervisor.ensureStarted()`，用户在界面输入第一句话前 Python 守护进程已处于 `daemon.ready` 热待命状态。
   - 每 `25s` 发送一次 `daemon.ping`：
     - 若守护进程意外崩溃退出（非主动 `shutdown`），`DaemonSupervisor` 按 `200ms -> 500ms -> 1.5s -> 3s` 指数退避自动重拉起（若 60 秒内连续崩溃超过 5 次则熔断报错提示检查运行环境）；
     - 崩溃瞬间所有处于 `running` / `waiting_gate` 的会话自动收到友好中断回执并置为 `error` 状态，用户点“继续”时新守护进程自动从磁盘 `checkpoint.json` 续跑（`reconcile_interrupted_tools` 自动补齐悬空工具回执）。
   - **内存安全阀**：当 `daemon.pong` 上报 `rssMb > 1200` 且当前 `activeTurns === 0` 时，宿主在后台静默触发一次无感优雅滚动重启（`shutdown` + 重新预热），彻底杜绝第三方 C 扩展长周期内存碎片累积。
2. **流式 `delta` 双层节流阀（彻底消灭主线程同步写盘卡顿）**：
   - **第一层（UI 帧率对齐合并，`40ms`）**：内存累积 `assistantMsg.text += delta`，每 `40ms` 向渲染进程合并发送一次 `message.updated` IPC 事件，前端流式打字机既丝滑又不会塞满渲染队列。
   - **第二层（磁盘异步原子节流落盘，`400ms`）**：新增 `MessagePersistBuffer`，流式期间每 `400ms` 才触发一次异步写盘（`fs.promises.writeFile(tmp) -> fs.promises.rename(target)`，不再阻塞 Electron 主线程事件循环）；当遇到 `gate`、`turn.completed`、`turn.failed` 或 `app.on('before-quit')` 时立即执行 `flushSync()` 保证 0 丢字。
3. **优雅停机与热更新无缝配合**：
   - `app.on('before-quit')` 与 `updater:quitAndInstall` 触发时，先调用 `supervisor.shutdown(800)`：发送 `daemon.shutdown` 等待最多 `800ms` 让守护进程刷盘并清理派生子进程；若超时未退，立即调用 M12 已实现的 `killProcessTree(daemonChild)` 兜底强杀，确保 NSIS 热更新安装器绝不遭遇文件句柄占用。

### 4.3 彻底统一“主从双份记忆分裂（Split-Brain）”

借常驻化契机，一次性理顺 Electron 与 Python 的状态职责边界：

1. **单一权威源原则（Single Source of Truth）**：
   - **Python `.workspace/.state/checkpoint.json`（及守护进程内存中的 `actor.memory`）** 是大模型推理上下文的**唯一权威源**（完整保有 `Msg`、`reasoning_content`、`tool_use` / `tool_result` 配对、`loaded_skills` 与五步看板状态）。
   - **Electron `messages/<sessionId>.json`** 明确降级为**前端 UI 聊天时间线视图存储（UI View Store）**，只负责左侧气泡、折叠工具耗时卡片与门禁历史展示，不再在每轮 `turn.start` 时反向截取 16 条纯文本覆盖或干扰 Python 记忆（仅当 `.workspace/.state/checkpoint.json` 不存在且 UI 存在旧历史时，才作为一次性迁移种子传入）。
2. **修复切换 `sourceDir` 粗暴清空记忆的问题**：
   - 改造 `runtime/session_state.py` 中的 `SessionStateManager.load(current_source_dir)`：
   - 当检测到 `saved_dir != current_source_dir` 时，**不再 `return None` 丢弃历史检查点**，而是正常加载原 `memory` 与 `loaded_skills`，并在本轮推理前由编排器向 `memory` 注入一条显式系统变更事件：
     > `[系统事件] 当前会话绑定的只读参考资料目录已由 "<旧目录>" 切换为 "<新目录>"。此前工作区（workspace）已落盘的草稿与技能规程依然有效；如需查阅新目录资料，请重新调用 scan_directory 或 ingest_documents。`

---

## 五、三阶段平滑迁移实施路线与验收标准

为保证现有已验收的 M1~M12 功能（特别是青天质检、多模型路由、自动热更新）零回归风险，建议分三个紧凑阶段落地：

### Phase 1：流式 I/O 节流与记忆源统一（✅ 已完成验收）
- **落地文件**：`src/main/stream-throttle.ts`、`src/main/store.ts`、`src/main/runtime-bridge.ts`、`runtime/session_state.py`、`runtime/orchestrator.py`、`tests/ts/stream-throttle.test.ts`、`tests/python/test_m13_phase1_continuity.py`。
- **交付内容**：
  1. 落地 `40ms` UI 流式合并广播 + `400ms` 原子落盘节流器（门禁、退出与终态强制 `flush` 零丢字）；
  2. 修复 `SessionStateManager.load()` 切换 `source_directory` 时的平滑系统通知注入，不再清空历史记忆与已加载技能。

### Phase 2：Python 多路复用常驻守护内核（✅ 已完成验收）
- **落地文件**：`runtime/daemon.py`、`runtime/main.py`、`runtime/tools_exec.py`、`runtime/tools_subagent.py`、`runtime/orchestrator.py`、`tests/python/test_m13_phase2_daemon.py`。
- **交付内容**：
  1. 实现 `RuntimeDaemon`、`SessionActor`、`asyncio.Future` 门禁唤醒、同步工具 `asyncio.to_thread` 线程卸载、单会话 `turn.cancel` 软取消及 30 分钟空闲 LRU / 10 分钟 OCR 内存释放；
  2. `runtime/main.py` 新增 `--daemon` 启动入口，同时 100% 保留 `--ipc` 单轮模式与 CLI 模式。

### Phase 3：Electron `DaemonSupervisor` 切换与全链路压测（✅ 已完成验收）
- **落地文件**：`src/main/daemon-supervisor.ts`、`src/main/runtime-bridge.ts`、`src/main/index.ts`、`tests/ts/daemon-supervisor.test.ts`。
- **交付内容**：
  1. 默认启用常驻守护模式（窗口启动即静默预热），并保留环境变量 `MAYI_RUNTIME_MODE=oneshot` 一键回退开关；
  2. 消除主从双份记忆分裂（当工作区存在权威 `checkpoint.json` 时不再重复灌入纯文本 `history`），对接 `before-quit` 与 `updater:quitAndInstall` 优雅停机 + `killProcessTree` 双重兜底；
  3. 通过多会话并发互不串台、A 会话取消不影响 B 会话、守护进程崩溃指数退避重拉起与熔断、高 RSS 空闲滚动重启及跨语言真实进程联调测试。

### 预期量化收益对比

| 核心指标 | 改造前（单轮 `spawn --ipc`） | 改造后（全局常驻 `RuntimeDaemon`） | 提升幅度 |
| :--- | :--- | :--- | :--- |
| **本地内核启动至发出首包请求耗时** | `1,800ms ~ 5,500ms` / 轮 | **`< 60ms` / 轮**（含连接池复用免握手） | **提速 30 ~ 80 倍** |
| **开启 5 个会话时的 Python 总内存** | 峰值或并存可达 `1.2GB ~ 1.5GB` | 稳定常驻 **`240MB ~ 320MB`**（含 LRU 休眠） | **内存下降 ~75%** |
| **5,000 字长回复期间的主线程写盘次数** | `300 ~ 500` 次同步阻塞全量写 | **`8 ~ 15` 次后台异步节流写** | **磁盘 I/O 减少 95%+** |
| **点击“停止任务”到可发下一句话耗时** | 杀进程 + 下轮重新冷启动 `3~6s` | 协程软取消 + 检查点自愈 **`< 100ms` 立即可发** | **瞬时响应** |
