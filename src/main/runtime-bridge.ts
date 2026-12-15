import { spawn, spawnSync, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { existsSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { StringDecoder } from 'node:string_decoder'
import type { ChatMessage, CognitiveStep, RendererEvent, ToolExecutionRecord } from '../shared/protocol'
import { DaemonSupervisor, type DaemonSupervisorOptions } from './daemon-supervisor'
import { getReadyManagedPythonExecutable, type PythonRuntimeBootstrapService } from './python-bootstrap'
import type { LocalAppStore } from './store'
import { ThrottledMessageSink } from './stream-throttle'
import { validateSourceDirectory } from './workspace-guard'

export type RuntimeExecutionMode = 'daemon' | 'oneshot'

export interface RuntimeBridgeOptions {
  mode?: RuntimeExecutionMode
  daemonOptions?: DaemonSupervisorOptions
  bootstrap?: PythonRuntimeBootstrapService
}

/**
 * 从用户消息中智能识别显式附带的本地文件夹路径（支持带引号含空格路径，或未加引号的连续路径Token）。
 */
export function extractSourceDirFromPrompt(prompt: string): string | null {
  const quoted = prompt.match(/(?:资料目录|文件夹(?:路径|地址)?|目录(?:路径|地址)?)\s*[:：=]\s*(?:"([^"\r\n]+)"|'([^'\r\n]+)'|“([^”\r\n]+)”)/)
  const quotedHit = quoted?.[1] || quoted?.[2] || quoted?.[3]
  if (quotedHit) return quotedHit.trim()

  const unquoted = prompt.match(/(?:资料目录|文件夹(?:路径|地址)?|目录(?:路径|地址)?)\s*[:：=]\s*([a-zA-Z]:[\\/][^\s"“'\r\n]+|\/[^\s"“'\r\n]+)/)
  if (unquoted?.[1]) return unquoted[1].trim()

  for (const rawLine of prompt.split(/\r?\n/)) {
    const line = rawLine.trim().replace(/^["“']|["”']$/g, '')
    if (/^[a-zA-Z]:[\\/].+/.test(line) && existsSync(line)) {
      return line
    }
  }
  return null
}

/**
 * 探测可用的项目私有 Python 解释器（优先当前工程 .venv，开发态可平滑回退同级缓存环境）。
 */
export function resolvePythonExecutable(projectRoot: string): string {
  const portableExe =
    process.platform === 'win32'
      ? join(projectRoot, 'python', 'python.exe')
      : join(projectRoot, 'python', 'bin', 'python3')
  const winRel = join('.venv', 'Scripts', 'python.exe')
  const unixRel = join('.venv', 'bin', 'python')
  const rel = process.platform === 'win32' ? winRel : unixRel

  // 优先顺序：显式环境变量 -> 离线内置便携目录 -> AppData 壳肉分离独立 Python 底座 -> 本地开发 .venv（不盲目回退系统裸 python 以防命中 Win11 商店假桩）
  const managedAppDataExe = getReadyManagedPythonExecutable()
  const candidates = [
    process.env.MAYI_PYTHON_EXECUTABLE,
    portableExe,
    managedAppDataExe,
    join(projectRoot, rel),
    join(resolve(projectRoot, '..', 'mayi-agent'), rel)
  ].filter((item): item is string => Boolean(item))

  for (const cand of candidates) {
    if (existsSync(cand)) return cand
  }
  throw new Error('本地 Python 智能体引擎尚未就绪，请等待首次自动初始化完成或点击重试')
}

/**
 * 跨平台整棵回收指定子进程及其派生的全部孙子进程（如 run_python 子脚本、PowerShell 与后台 Word/WPS COM 进程）。
 * 解决 Windows 下普通 `child.kill()` 仅终止顶层进程、遗留孤儿进程占内存并死锁 `.docx` 交付文件的问题。
 */
export function killProcessTree(
  child: Pick<ChildProcessWithoutNullStreams, 'pid' | 'kill' | 'killed' | 'stdin'>,
  execSyncFn: typeof spawnSync = spawnSync
): void {
  try {
    // 先关闭标准输入流，使可能挂起在门禁 readline() 上的子线程立即收到 EOF 退出阻塞。
    child.stdin?.end()
  } catch {
    // 忽略已关闭管道异常
  }

  const pid = child.pid
  if (typeof pid === 'number' && pid > 0) {
    if (process.platform === 'win32') {
      const res = execSyncFn('taskkill', ['/F', '/T', '/PID', String(pid)], {
        windowsHide: true,
        stdio: 'ignore'
      })
      if (res.status === 0) return
    } else {
      try {
        process.kill(-pid, 'SIGKILL')
        return
      } catch {
        // 未开启独立进程组时回退直接杀死子进程
      }
    }
  }

  try {
    if (!child.killed) {
      child.kill('SIGKILL')
    }
  } catch {
    // 进程已退出时忽略
  }
}

/**
 * 解析当前生效的 Python 运行时调度模式：默认启用 `daemon` 常驻多路复用，支持 `MAYI_RUNTIME_MODE=oneshot` 一键回退。
 */
export function resolveRuntimeMode(explicit?: RuntimeExecutionMode): RuntimeExecutionMode {
  if (explicit) return explicit
  return (process.env.MAYI_RUNTIME_MODE || '').trim().toLowerCase() === 'oneshot' ? 'oneshot' : 'daemon'
}

/**
 * 管理 Electron 主进程与 Python AgentScope 薄内核之间的会话调度、流式节流、门禁响应与进程生命周期。
 * - 默认模式（`daemon`）：委托 `DaemonSupervisor` 复用单一常驻 Python 守护进程，零冷启动开销；
 * - 兼容模式（`oneshot`）：保持每轮 `spawn --ipc` 独立子进程，便于紧急排障对比。
 */
export class PythonRuntimeBridge {
  private readonly mode: RuntimeExecutionMode
  private readonly supervisor: DaemonSupervisor | null
  private readonly bootstrap?: PythonRuntimeBootstrapService
  private readonly activeProcesses = new Map<string, ChildProcessWithoutNullStreams>()

  constructor(
    private readonly projectRoot: string,
    private readonly runtimeEntry: string,
    private readonly store: LocalAppStore,
    private readonly emitToRenderer: (event: RendererEvent) => void,
    options: RuntimeBridgeOptions = {}
  ) {
    this.mode = resolveRuntimeMode(options.mode)
    this.bootstrap = options.bootstrap
    this.supervisor =
      this.mode === 'daemon'
        ? new DaemonSupervisor(projectRoot, runtimeEntry, options.daemonOptions)
        : null
  }

  /**
   * 应用就绪后先确保 AppData Python 底座初始化完成（已存在时 0ms 通过，纯净客户机首次启动时自动从服务器拉取解压），随后后台静默预热常驻守护进程。
   */
  prewarm(): void {
    if (this.bootstrap && !this.bootstrap.detectImmediatePython()) {
      void this.bootstrap
        .ensureReady()
        .then(() => {
          this.supervisor?.prewarm()
        })
        .catch(() => {
          // 错误状态已由 bootstrap 实时广播给前端初始化引导卡片展示
        })
      return
    }
    this.supervisor?.prewarm()
  }

  /**
   * 启动一轮用户对话推理，实时将流式增量、工具调用、五步进度与门禁卡片推送至前端工作台。
   */
  async runTurn(sessionId: string, prompt: string): Promise<void> {
    if (this.isSessionBusy(sessionId)) {
      throw new Error('当前会话已有正在执行的任务，请先等待完成或点击停止')
    }

    let session = this.store.getSession(sessionId)
    const detectedDir = extractSourceDirFromPrompt(prompt)
    if (detectedDir) {
      const check = validateSourceDirectory(detectedDir)
      if (check.ok && check.canonical) {
        session = this.store.saveSession({ ...session, sourceDir: check.canonical })
      }
    }

    const previousMessages = this.store.getMessages(sessionId)
    if (previousMessages.length === 0 && session.title === '新建智能体任务') {
      session = this.store.saveSession({ ...session, title: prompt.trim().slice(0, 36) })
    }

    const userMsg: ChatMessage = {
      id: randomUUID(),
      sessionId,
      role: 'user',
      text: prompt.trim(),
      tools: [],
      createdAt: Date.now()
    }
    this.store.upsertMessage(sessionId, userMsg)
    this.emitToRenderer({ type: 'message.updated', sessionId, message: userMsg })

    const assistantMsg: ChatMessage = {
      id: randomUUID(),
      sessionId,
      role: 'assistant',
      text: '',
      tools: [],
      createdAt: Date.now()
    }
    this.store.upsertMessage(sessionId, assistantMsg)
    session = this.store.saveSession({ ...session, status: 'running' })
    this.emitToRenderer({ type: 'session.updated', session })
    this.emitToRenderer({ type: 'message.updated', sessionId, message: assistantMsg })

    const settings = this.store.getSettings()
    // 消除主从双份记忆分裂：当工作区权威 checkpoint.json 已存在时不再重复灌入纯文本历史，仅在无检查点的旧会话冷迁移时传入种子。
    const checkpointPath = join(session.workspaceDir, '.workspace', '.state', 'checkpoint.json')
    const historyPayload = existsSync(checkpointPath)
      ? []
      : previousMessages
          .filter((m) => !m.isError && m.text.trim())
          .slice(-16)
          .map((m) => ({ role: m.role, content: m.text }))

    const configPayload = {
      api_key: settings.apiKey,
      base_url: settings.baseUrl,
      model: settings.model,
      reasoning_model: settings.reasoningModel || '',
      vision_base_url: settings.visionBaseUrl || '',
      vision_api_key: settings.visionApiKey || '',
      vision_model: settings.visionModel || 'qwen3-vl-plus',
      auto_approve_gates: settings.autoApproveGates
    }

    // 流式 delta / 工具状态走双层节流（40ms UI 合并 + 400ms 磁盘节流），关键节点走 flush 立即落盘。
    const sink = new ThrottledMessageSink(
      (msg) => this.store.upsertMessage(sessionId, msg),
      (msg) => this.emitToRenderer({ type: 'message.updated', sessionId, message: msg })
    )
    const touchAssistant = (): void => sink.touch(assistantMsg)
    const syncAssistant = (): void => sink.flush(assistantMsg)

    const handleEventFrame = (frame: Record<string, unknown>): void => {
      const type = String(frame.type || '')
      if (type === 'delta') {
        assistantMsg.text += String(frame.text || '')
        touchAssistant()
      } else if (type === 'tool') {
        const exec = frame.execution as ToolExecutionRecord
        if (!exec?.id) return
        const idx = assistantMsg.tools.findIndex((t) => t.id === exec.id)
        if (idx >= 0) {
          assistantMsg.tools[idx] = exec
        } else {
          assistantMsg.tools.push(exec)
        }
        touchAssistant()
      } else if (type === 'steps') {
        const steps = (frame.steps as CognitiveStep[]) || []
        session = this.store.saveSession({ ...session, steps })
        this.emitToRenderer({ type: 'session.updated', session })
      } else if (type === 'workspace_changed') {
        const files = this.store.scanWorkspaceFiles(sessionId)
        this.emitToRenderer({
          type: 'workspace.files',
          sessionId,
          files,
          changedPath: typeof frame.path === 'string' ? frame.path : undefined
        })
      } else if (type === 'activity') {
        this.emitToRenderer({
          type: 'activity.status',
          sessionId,
          label: String(frame.label || '')
        })
      } else if (type === 'subagent_status') {
        this.emitToRenderer({
          type: 'subagent.status',
          sessionId,
          id: String(frame.id || ''),
          title: String(frame.title || ''),
          status: String(frame.status || '')
        })
      } else if (type === 'gate') {
        assistantMsg.gate = {
          id: String(frame.id || ''),
          kind: String(frame.kind || 'plan_approval'),
          title: String(frame.title || '请确认规划方案'),
          summary: String(frame.summary || ''),
          reviewFiles: Array.isArray(frame.reviewFiles) ? frame.reviewFiles.map(String) : [],
          resolved: false
        }
        session = this.store.saveSession({ ...session, status: 'waiting_gate' })
        this.emitToRenderer({ type: 'session.updated', session })
        syncAssistant()
      } else if (type === 'result') {
        const finalText = String(frame.text || '').trim()
        if (finalText && !assistantMsg.text.trim()) {
          assistantMsg.text = finalText
        }
        syncAssistant()
        const files = this.store.scanWorkspaceFiles(sessionId)
        this.emitToRenderer({ type: 'workspace.files', sessionId, files })
      } else if (type === 'error') {
        assistantMsg.isError = true
        assistantMsg.text = assistantMsg.text
          ? `${assistantMsg.text}\n\n⚠️ 执行中止：${String(frame.message || '未知错误')}`
          : `⚠️ 执行错误：${String(frame.message || '未知错误')}`
        syncAssistant()
      }
    }

    const finalizeAssistantState = (succeeded: boolean, fallbackNotice?: string, markError = false): void => {
      for (const tool of assistantMsg.tools) {
        if (tool.status === 'running') {
          tool.status = succeeded ? 'succeeded' : 'failed'
        }
      }
      if (assistantMsg.gate && !assistantMsg.gate.resolved) {
        assistantMsg.gate = {
          ...assistantMsg.gate,
          resolved: true,
          approved: false,
          feedback: '任务已中止'
        }
      }
      if (markError) {
        assistantMsg.isError = true
      }
      if (fallbackNotice) {
        if (!assistantMsg.text.trim()) {
          assistantMsg.text = fallbackNotice
        } else if (markError && !assistantMsg.text.includes('⚠️')) {
          assistantMsg.text = `${assistantMsg.text}\n\n${fallbackNotice}`
        }
      }
      syncAssistant()
      sink.dispose()
      try {
        const current = this.store.getSession(sessionId)
        const finalStatus = assistantMsg.isError ? 'error' : 'idle'
        session = this.store.saveSession({ ...current, status: finalStatus })
        this.emitToRenderer({ type: 'session.updated', session })
      } catch {
        // 会话在运行期间已被用户主动删除时忽略状态回写
      }
    }

    if (this.bootstrap) {
      try {
        await this.bootstrap.ensureReady()
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err)
        finalizeAssistantState(false, `⚠️ 本地智能体引擎尚未初始化完成：${msg}`, true)
        return
      }
    }

    if (this.supervisor) {
      try {
        const outcome = await this.supervisor.runTurn(
          {
            sessionId,
            workspace: session.workspaceDir,
            sourceDirectory: session.sourceDir,
            prompt: prompt.trim(),
            history: historyPayload,
            config: configPayload
          },
          handleEventFrame
        )
        if (outcome.status === 'ok') {
          finalizeAssistantState(true)
        } else if (outcome.status === 'cancelled') {
          finalizeAssistantState(
            false,
            '⏹️ 任务已停止（当前工作区已落盘成果与检查点均完整保留，可随时发送“继续”恢复）。',
            false
          )
        } else {
          finalizeAssistantState(false, `⚠️ 执行错误：${outcome.message || '未知错误'}`, true)
        }
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err)
        finalizeAssistantState(false, `⚠️ 守护进程启动或调度失败：${msg}`, true)
      }
      return
    }

    // 兼容回退分支（MAYI_RUNTIME_MODE=oneshot）：每轮拉起独立 Python --ipc 子进程
    const pythonExe = resolvePythonExecutable(this.projectRoot)
    const requestPayload = {
      workspace: session.workspaceDir,
      source_directory: session.sourceDir,
      prompt: prompt.trim(),
      history: historyPayload,
      config: configPayload
    }

    await new Promise<void>((resolveTurn) => {
      const child = spawn(pythonExe, [this.runtimeEntry, '--ipc'], {
        cwd: this.projectRoot,
        env: {
          ...process.env,
          PYTHONUTF8: '1',
          PYTHONIOENCODING: 'utf-8',
          DISABLE_SQLALCHEMY_CEXT_RUNTIME: '1'
        },
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true
      })
      this.activeProcesses.set(sessionId, child)

      let stdoutRest = ''
      let stderrText = ''
      const outDecoder = new StringDecoder('utf8')
      const errDecoder = new StringDecoder('utf8')

      child.stdout.on('data', (chunk: Buffer) => {
        stdoutRest += outDecoder.write(chunk)
        const lines = stdoutRest.split('\n')
        stdoutRest = lines.pop() || ''
        for (const line of lines) {
          const trimmed = line.trim()
          if (!trimmed) continue
          try {
            handleEventFrame(JSON.parse(trimmed))
          } catch {
            // 忽略非 JSON 杂讯行
          }
        }
      })

      child.stderr.on('data', (chunk: Buffer) => {
        stderrText += errDecoder.write(chunk)
        if (stderrText.length > 8000) stderrText = stderrText.slice(-8000)
      })

      child.on('close', (code) => {
        this.activeProcesses.delete(sessionId)
        const failed = code !== 0 && !assistantMsg.isError && !assistantMsg.text.trim()
        const notice = failed
          ? `任务已停止或异常退出 (code=${code})${stderrText.trim() ? `\n${stderrText.trim().slice(-600)}` : ''}`
          : undefined
        finalizeAssistantState(code === 0, notice, failed || Boolean(assistantMsg.isError))
        resolveTurn()
      })

      child.stdin.write(JSON.stringify(requestPayload) + '\n', 'utf8')
    })
  }

  /**
   * 判断指定会话是否正在执行推理任务。
   */
  isSessionBusy(sessionId: string): boolean {
    if (this.supervisor) {
      return this.supervisor.hasActiveTurn(sessionId)
    }
    return this.activeProcesses.has(sessionId)
  }

  /**
   * 将前端用户对门禁卡片的确认或修改意见写回正在挂起等待的后台会话。
   */
  respondToGate(sessionId: string, gateId: string, approved: boolean, feedback = ''): void {
    if (!this.isSessionBusy(sessionId)) {
      throw new Error('该门禁对应的后台任务已结束，请直接发送新消息继续')
    }

    const messages = this.store.getMessages(sessionId)
    const targetMsg = messages.find((m) => m.gate?.id === gateId)
    if (targetMsg?.gate) {
      targetMsg.gate = { ...targetMsg.gate, resolved: true, approved, feedback }
      this.store.upsertMessage(sessionId, targetMsg)
      this.emitToRenderer({ type: 'message.updated', sessionId, message: targetMsg })
    }

    const updatedSession = this.store.saveSession({ ...this.store.getSession(sessionId), status: 'running' })
    this.emitToRenderer({ type: 'session.updated', session: updatedSession })

    if (this.supervisor) {
      this.supervisor.respondGate(sessionId, gateId, approved, feedback)
      return
    }

    const child = this.activeProcesses.get(sessionId)
    child?.stdin.write(
      JSON.stringify({
        type: 'gate_response',
        id: gateId,
        approved,
        feedback
      }) + '\n',
      'utf8'
    )
  }

  /**
   * 立即终止指定会话当前推理轮次（常驻模式下走协程软取消 + 定点子进程回收，不重启守护进程）。
   */
  cancel(sessionId: string): void {
    if (this.supervisor) {
      this.supervisor.cancelTurn(sessionId)
      return
    }
    const child = this.activeProcesses.get(sessionId)
    if (child) {
      this.activeProcesses.delete(sessionId)
      killProcessTree(child)
    }
  }

  /**
   * 删除会话时清理守护进程内的内存 Actor 与可能派生的活动进程。
   */
  evictSession(sessionId: string): void {
    if (this.supervisor) {
      this.supervisor.evictSession(sessionId)
      return
    }
    this.cancel(sessionId)
  }

  /**
   * 异步优雅关闭常驻守护进程与所有活动子进程（用于热更新安装前或优雅退出）。
   */
  async shutdown(timeoutMs = 800): Promise<void> {
    this.killOneshotProcesses()
    if (this.supervisor) {
      await this.supervisor.shutdown(timeoutMs)
    }
  }

  /**
   * 在应用退出瞬间同步兜底回收常驻守护进程与所有会话后台进程树，杜绝残留孤儿进程。
   */
  cancelAll(): void {
    this.killOneshotProcesses()
    this.supervisor?.forceKillSync()
  }

  private killOneshotProcesses(): void {
    for (const [sessionId, child] of this.activeProcesses.entries()) {
      this.activeProcesses.delete(sessionId)
      killProcessTree(child)
    }
  }
}
