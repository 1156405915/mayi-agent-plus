import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { StringDecoder } from 'node:string_decoder'
import { killProcessTree, resolvePythonExecutable } from './runtime-bridge'

/**
 * 守护进程启动与运行期配置参数（支持单测注入短超时与自定义进程工厂）。
 */
export interface DaemonSupervisorOptions {
  readyTimeoutMs?: number
  heartbeatIntervalMs?: number
  rssRestartThresholdMb?: number
  maxCrashesPerMinute?: number
  backoffScheduleMs?: number[]
  resolvePythonFn?: (projectRoot: string) => string
  spawnFn?: (
    command: string,
    args: string[],
    options: Parameters<typeof spawn>[2]
  ) => ChildProcessWithoutNullStreams
  killTreeFn?: (child: Pick<ChildProcessWithoutNullStreams, 'pid' | 'kill' | 'killed' | 'stdin'>) => void
}

/**
 * 发起单轮守护推理请求的参数负载。
 */
export interface DaemonTurnStartPayload {
  sessionId: string
  turnId?: string
  workspace: string
  sourceDirectory: string
  prompt: string
  history: Array<{ role: string; content: string }>
  config: Record<string, unknown>
}

/**
 * 单轮守护推理结束时的终态结果。
 */
export interface DaemonTurnOutcome {
  turnId: string
  status: 'ok' | 'cancelled' | 'failed'
  errorType?: string
  message?: string
}

interface ActiveTurnHandle {
  sessionId: string
  turnId: string
  onEvent: (event: Record<string, unknown>) => void
  resolve: (outcome: DaemonTurnOutcome) => void
}

/**
 * 常驻 Python 守护进程监管器（阶段三）：
 * - 负责全局单一 `runtime/main.py --daemon` 进程的后台静默预热与 NDJSON-RPC 帧多路复用；
 * - 维护 25s 心跳探活与高内存水位（空闲且 RSS 超阈值）无感滚动重启；
 * - 当守护进程意外崩溃时，自动向运行中会话下发友好中断终态，并按指数退避自动重拉起（带 60s 连续崩溃熔断保护）；
 * - 应用退出或热更新安装前执行限时优雅停机握手，超时自动回退 `killProcessTree` 整树强杀。
 */
export class DaemonSupervisor {
  private readonly readyTimeoutMs: number
  private readonly heartbeatIntervalMs: number
  private readonly rssRestartThresholdMb: number
  private readonly maxCrashesPerMinute: number
  private readonly backoffScheduleMs: number[]
  private readonly resolvePythonFn: (projectRoot: string) => string
  private readonly spawnFn: NonNullable<DaemonSupervisorOptions['spawnFn']>
  private readonly killTreeFn: NonNullable<DaemonSupervisorOptions['killTreeFn']>

  private child: ChildProcessWithoutNullStreams | null = null
  private readyPromise: Promise<void> | null = null
  private isReady = false
  private shuttingDown = false
  private rollingRestartPending = false
  private stderrTail = ''

  private readonly activeTurns = new Map<string, ActiveTurnHandle>()
  private readonly pendingPings = new Map<string, (frame: Record<string, unknown>) => void>()
  private crashTimestamps: number[] = []
  private consecutiveCrashes = 0
  private restartTimer: ReturnType<typeof setTimeout> | null = null
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null

  constructor(
    private readonly projectRoot: string,
    private readonly runtimeEntry: string,
    options: DaemonSupervisorOptions = {}
  ) {
    this.readyTimeoutMs = options.readyTimeoutMs ?? 45_000
    this.heartbeatIntervalMs = options.heartbeatIntervalMs ?? 25_000
    this.rssRestartThresholdMb = options.rssRestartThresholdMb ?? 1200
    this.maxCrashesPerMinute = options.maxCrashesPerMinute ?? 5
    this.backoffScheduleMs = options.backoffScheduleMs ?? [200, 500, 1500, 3000]
    this.resolvePythonFn = options.resolvePythonFn ?? resolvePythonExecutable
    this.spawnFn =
      options.spawnFn ??
      ((cmd, args, opts) => spawn(cmd, args, opts) as unknown as ChildProcessWithoutNullStreams)
    this.killTreeFn = options.killTreeFn ?? ((proc) => killProcessTree(proc))
  }

  /**
   * 应用启动后后台静默预热守护进程，吞掉首次预热异常以免阻塞主窗口渲染。
   */
  prewarm(): void {
    if (this.shuttingDown) return
    void this.ensureReady().catch(() => {
      // 预热失败（例如客户机尚未配置 Python）时延迟至用户首次发送消息时向 UI 明确报错
    })
  }

  /**
   * 确保守护进程已启动并完成 `daemon.ready` 握手；多会话并发调用时共享同一个启动 Promise。
   */
  async ensureReady(): Promise<void> {
    if (this.shuttingDown) {
      throw new Error('应用正在关闭，无法启动后台守护进程')
    }
    if (this.child && this.isReady) return
    if (this.readyPromise) return this.readyPromise

    const now = Date.now()
    this.crashTimestamps = this.crashTimestamps.filter((ts) => now - ts < 60_000)
    if (this.crashTimestamps.length >= this.maxCrashesPerMinute) {
      throw new Error(
        `Python 守护进程在 60 秒内连续异常退出 ${this.crashTimestamps.length} 次，已触发安全熔断，请检查运行环境或日志。`
      )
    }

    this.readyPromise = this.spawnDaemonProcess()
    try {
      await this.readyPromise
    } finally {
      this.readyPromise = null
    }
  }

  /**
   * 在常驻守护进程上启动一轮会话推理，流式回调内层事件并在收到终态帧时返回结果。
   */
  async runTurn(
    payload: DaemonTurnStartPayload,
    onEvent: (event: Record<string, unknown>) => void
  ): Promise<DaemonTurnOutcome> {
    if (this.hasActiveTurn(payload.sessionId)) {
      throw new Error('当前会话已有正在执行的任务，请先等待完成或点击停止')
    }
    await this.ensureReady()

    const turnId = payload.turnId || randomUUID()
    return await new Promise<DaemonTurnOutcome>((resolveTurn) => {
      this.activeTurns.set(payload.sessionId, {
        sessionId: payload.sessionId,
        turnId,
        onEvent,
        resolve: resolveTurn
      })
      try {
        this.writeFrame({
          op: 'turn.start',
          reqId: randomUUID(),
          sessionId: payload.sessionId,
          turnId,
          workspace: payload.workspace,
          sourceDirectory: payload.sourceDirectory,
          prompt: payload.prompt,
          history: payload.history,
          config: payload.config
        })
      } catch (err) {
        this.activeTurns.delete(payload.sessionId)
        resolveTurn({
          turnId,
          status: 'failed',
          errorType: 'DaemonWriteError',
          message: err instanceof Error ? err.message : String(err)
        })
      }
    })
  }

  /**
   * 判断指定会话在守护进程中是否有正在运行的轮次。
   */
  hasActiveTurn(sessionId: string): boolean {
    return this.activeTurns.has(sessionId)
  }

  /**
   * 将前端门禁审批决策转发给守护进程内挂起的会话协程。
   */
  respondGate(sessionId: string, gateId: string, approved: boolean, feedback = ''): void {
    const active = this.activeTurns.get(sessionId)
    if (!active || !this.child || !this.isReady) {
      throw new Error('该门禁对应的后台任务已结束，请直接发送新消息继续')
    }
    this.writeFrame({
      op: 'gate.respond',
      sessionId,
      turnId: active.turnId,
      gateId,
      approved,
      feedback
    })
  }

  /**
   * 定向软中断单个会话的当前推理轮次（不杀死常驻守护进程，不影响其他并行会话）。
   */
  cancelTurn(sessionId: string): void {
    const active = this.activeTurns.get(sessionId)
    if (!active || !this.child || !this.isReady) return
    try {
      this.writeFrame({
        op: 'turn.cancel',
        sessionId,
        turnId: active.turnId
      })
    } catch {
      // 管道异常时由 close 事件统一兜底收敛
    }
  }

  /**
   * 会话被删除时通知守护进程清理对应内存 Actor 并回收其派生子进程。
   */
  evictSession(sessionId: string): void {
    if (!this.child || !this.isReady) return
    try {
      this.writeFrame({
        op: 'session.evict',
        sessionId
      })
    } catch {
      // 守护未运行时忽略
    }
  }

  /**
   * 主动发起一次心跳探测，用于单测与内存水位巡检。
   */
  async ping(timeoutMs = 4000): Promise<Record<string, unknown>> {
    await this.ensureReady()
    const reqId = `hb_${randomUUID().slice(0, 8)}`
    return await new Promise<Record<string, unknown>>((resolvePing, rejectPing) => {
      const timer = setTimeout(() => {
        this.pendingPings.delete(reqId)
        rejectPing(new Error('守护进程心跳响应超时'))
      }, timeoutMs)
      this.pendingPings.set(reqId, (frame) => {
        clearTimeout(timer)
        resolvePing(frame)
      })
      try {
        this.writeFrame({ op: 'daemon.ping', reqId })
      } catch (err) {
        clearTimeout(timer)
        this.pendingPings.delete(reqId)
        rejectPing(err instanceof Error ? err : new Error(String(err)))
      }
    })
  }

  /**
   * 优雅停机握手：发送 `daemon.shutdown` 等待守护进程刷盘并回收子进程；超时则整树强杀。
   */
  async shutdown(timeoutMs = 800): Promise<void> {
    this.shuttingDown = true
    this.clearTimers()

    const proc = this.child
    if (!proc) return

    await new Promise<void>((resolveShutdown) => {
      let settled = false
      const finish = (): void => {
        if (settled) return
        settled = true
        resolveShutdown()
      }

      const timer = setTimeout(() => {
        this.killTreeFn(proc)
        finish()
      }, timeoutMs)

      proc.once('close', () => {
        clearTimeout(timer)
        finish()
      })

      try {
        this.writeFrame({ op: 'daemon.shutdown', reqId: 'bye' })
        proc.stdin?.end()
      } catch {
        clearTimeout(timer)
        this.killTreeFn(proc)
        finish()
      }
    })
    this.child = null
    this.isReady = false
  }

  /**
   * 同步立即整树强杀守护进程及其所有后代进程（用于进程退出钩子最后一道同步防线）。
   */
  forceKillSync(): void {
    this.shuttingDown = true
    this.clearTimers()
    const proc = this.child
    this.child = null
    this.isReady = false
    if (proc) {
      this.killTreeFn(proc)
    }
  }

  // ------------------------------------------------------------------ 内部进程生命周期管理

  /**
   * 拉起 Python 守护子进程并等待 `daemon.ready` 帧。
   */
  private async spawnDaemonProcess(): Promise<void> {
    const pythonExe = this.resolvePythonFn(this.projectRoot)
    await new Promise<void>((resolveReady, rejectReady) => {
      const proc = this.spawnFn(pythonExe, [this.runtimeEntry, '--daemon'], {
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
      this.child = proc
      this.isReady = false
      this.stderrTail = ''
      // 监听子进程 stdin 流异步错误（如对端提前退出产生 EPIPE），防止冒泡为 Node 未捕获异常。
      proc.stdin?.on('error', () => {
        // 管道断开由 proc.on('close') 统一接管收敛
      })

      let settledReady = false
      let stdoutRest = ''
      const outDecoder = new StringDecoder('utf8')
      const errDecoder = new StringDecoder('utf8')

      const readyTimer = setTimeout(() => {
        if (!settledReady) {
          settledReady = true
          if (this.child === proc) {
            this.child = null
            this.isReady = false
          }
          this.killTreeFn(proc)
          rejectReady(new Error(`Python 守护进程预热握手超时 (>${this.readyTimeoutMs}ms)`))
        }
      }, this.readyTimeoutMs)

      proc.stdout.on('data', (chunk: Buffer) => {
        stdoutRest += outDecoder.write(chunk)
        const lines = stdoutRest.split('\n')
        stdoutRest = lines.pop() || ''
        for (const line of lines) {
          const trimmed = line.trim()
          if (!trimmed) continue
          let frame: Record<string, unknown>
          try {
            frame = JSON.parse(trimmed) as Record<string, unknown>
          } catch {
            continue
          }
          if (frame.op === 'daemon.ready' && !settledReady) {
            settledReady = true
            clearTimeout(readyTimer)
            this.isReady = true
            this.consecutiveCrashes = 0
            this.startHeartbeatLoop()
            resolveReady()
            continue
          }
          this.dispatchDaemonFrame(frame)
        }
      })

      proc.stderr.on('data', (chunk: Buffer) => {
        this.stderrTail += errDecoder.write(chunk)
        if (this.stderrTail.length > 8000) {
          this.stderrTail = this.stderrTail.slice(-8000)
        }
      })

      proc.on('error', (err) => {
        if (!settledReady) {
          settledReady = true
          clearTimeout(readyTimer)
          rejectReady(err)
        }
      })

      proc.on('close', (code) => {
        clearTimeout(readyTimer)
        if (this.child === proc) {
          this.child = null
          this.isReady = false
        }
        this.stopHeartbeatLoop()
        this.pendingPings.clear()

        if (!settledReady) {
          settledReady = true
          rejectReady(
            new Error(
              `Python 守护进程启动失败 (code=${code})${this.stderrTail.trim() ? `: ${this.stderrTail.trim().slice(-400)}` : ''}`
            )
          )
          return
        }
        this.handleDaemonExit(code)
      })
    })
  }

  /**
   * 按 `op` 分发守护进程发回的事件帧、终态帧与心跳回执。
   */
  private dispatchDaemonFrame(frame: Record<string, unknown>): void {
    const op = String(frame.op || '')
    if (op === 'turn.event') {
      const sid = String(frame.sessionId || '')
      const turnId = String(frame.turnId || '')
      const handle = this.activeTurns.get(sid)
      if (handle && handle.turnId === turnId && frame.event && typeof frame.event === 'object') {
        handle.onEvent(frame.event as Record<string, unknown>)
      }
      return
    }

    if (op === 'turn.completed') {
      const sid = String(frame.sessionId || '')
      const turnId = String(frame.turnId || '')
      const handle = this.activeTurns.get(sid)
      if (handle && handle.turnId === turnId) {
        this.activeTurns.delete(sid)
        const rawStatus = String(frame.status || 'ok')
        handle.resolve({
          turnId,
          status: rawStatus === 'cancelled' ? 'cancelled' : 'ok'
        })
      }
      this.tryTriggerPendingRollingRestart()
      return
    }

    if (op === 'turn.failed') {
      const sid = String(frame.sessionId || '')
      const turnId = String(frame.turnId || '')
      const handle = this.activeTurns.get(sid)
      if (handle && handle.turnId === turnId) {
        this.activeTurns.delete(sid)
        handle.resolve({
          turnId,
          status: 'failed',
          errorType: String(frame.errorType || 'RuntimeError'),
          message: String(frame.message || '未知执行错误')
        })
      }
      this.tryTriggerPendingRollingRestart()
      return
    }

    if (op === 'daemon.pong') {
      const reqId = String(frame.reqId || '')
      const resolver = this.pendingPings.get(reqId)
      if (resolver) {
        this.pendingPings.delete(reqId)
        resolver(frame)
      }
      const rssMb = typeof frame.rssMb === 'number' ? frame.rssMb : 0
      const activeCount = typeof frame.activeTurns === 'number' ? frame.activeTurns : this.activeTurns.size
      if (rssMb > this.rssRestartThresholdMb) {
        this.rollingRestartPending = true
        if (activeCount === 0 && this.activeTurns.size === 0) {
          this.tryTriggerPendingRollingRestart()
        }
      }
    }
  }

  /**
   * 处理守护进程退出：收敛所有在途会话并按指数退避自动重拉起（主动停机或滚动重启除外）。
   */
  private handleDaemonExit(code: number | null): void {
    const errDetail = this.stderrTail.trim() ? `\n${this.stderrTail.trim().slice(-500)}` : ''
    for (const [sid, handle] of this.activeTurns.entries()) {
      this.activeTurns.delete(sid)
      handle.resolve({
        turnId: handle.turnId,
        status: this.shuttingDown ? 'cancelled' : 'failed',
        errorType: 'DaemonExited',
        message: this.shuttingDown
          ? '应用已退出，任务已安全停止'
          : `后台守护进程意外中断 (code=${code})，工作区检查点已保留，可直接发送“继续”从断点恢复。${errDetail}`
      })
    }

    if (this.shuttingDown) return

    if (this.rollingRestartPending) {
      this.rollingRestartPending = false
      this.prewarm()
      return
    }

    const now = Date.now()
    this.crashTimestamps.push(now)
    this.crashTimestamps = this.crashTimestamps.filter((ts) => now - ts < 60_000)
    this.consecutiveCrashes += 1

    if (this.crashTimestamps.length >= this.maxCrashesPerMinute) {
      return
    }

    const delayIdx = Math.min(this.consecutiveCrashes - 1, this.backoffScheduleMs.length - 1)
    const delayMs = this.backoffScheduleMs[Math.max(0, delayIdx)] ?? 1000
    if (this.restartTimer) clearTimeout(this.restartTimer)
    this.restartTimer = setTimeout(() => {
      this.restartTimer = null
      if (!this.shuttingDown) {
        this.prewarm()
      }
    }, delayMs)
  }

  /**
   * 当空闲且检测到内存水位超过安全阈值时，静默执行一次优雅滚动重启释放 C 扩展内存碎片。
   */
  private tryTriggerPendingRollingRestart(): void {
    if (!this.rollingRestartPending || this.shuttingDown || this.activeTurns.size > 0) return
    const proc = this.child
    if (!proc || !this.isReady) return
    try {
      this.writeFrame({ op: 'daemon.shutdown', reqId: 'rolling_restart' })
      proc.stdin?.end()
    } catch {
      this.killTreeFn(proc)
    }
  }

  /**
   * 向守护进程标准输入管道写入单帧 NDJSON。
   */
  private writeFrame(frame: Record<string, unknown>): void {
    const stdin = this.child?.stdin
    if (!stdin || stdin.destroyed || stdin.writableEnded || !stdin.writable) {
      throw new Error('Python 守护进程管道未就绪或已断开')
    }
    stdin.write(JSON.stringify(frame) + '\n', 'utf8')
  }

  private startHeartbeatLoop(): void {
    this.stopHeartbeatLoop()
    if (this.heartbeatIntervalMs <= 0) return
    this.heartbeatTimer = setInterval(() => {
      if (!this.shuttingDown && this.child && this.isReady) {
        void this.ping().catch(() => {
          // 单次心跳超时不立即杀进程，防止重负载 CPU 峰值误杀；若管道已死将由 close 事件接管
        })
      }
    }, this.heartbeatIntervalMs)
    this.heartbeatTimer.unref?.()
  }

  private stopHeartbeatLoop(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer)
      this.heartbeatTimer = null
    }
  }

  private clearTimers(): void {
    this.stopHeartbeatLoop()
    if (this.restartTimer) {
      clearTimeout(this.restartTimer)
      this.restartTimer = null
    }
  }
}
