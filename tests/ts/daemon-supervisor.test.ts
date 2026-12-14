import type { ChildProcessWithoutNullStreams } from 'node:child_process'
import { EventEmitter } from 'node:events'
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { PassThrough } from 'node:stream'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { DaemonSupervisor } from '../../src/main/daemon-supervisor'
import { PythonRuntimeBridge } from '../../src/main/runtime-bridge'
import { LocalAppStore } from '../../src/main/store'
import type { RendererEvent } from '../../src/shared/protocol'

interface FakeDaemonChild {
  proc: ChildProcessWithoutNullStreams
  inboundFrames: Array<Record<string, unknown>>
  onFrame: (handler: (frame: Record<string, unknown>) => void) => void
  sendToHost: (frame: Record<string, unknown>) => void
  exit: (code: number | null) => void
}

/**
 * 构造一个完全可控的内存级伪守护子进程，通过 PassThrough 流模拟真实的 NDJSON stdin/stdout 双向管道。
 */
function createFakeDaemonChild(pid = 51000): FakeDaemonChild {
  const emitter = new EventEmitter()
  const stdin = new PassThrough()
  const stdout = new PassThrough()
  const stderr = new PassThrough()
  const inboundFrames: Array<Record<string, unknown>> = []
  const listeners: Array<(frame: Record<string, unknown>) => void> = []

  let rest = ''
  stdin.on('data', (chunk: Buffer) => {
    rest += chunk.toString('utf8')
    const lines = rest.split('\n')
    rest = lines.pop() || ''
    for (const line of lines) {
      const trimmed = line.trim()
      if (!trimmed) continue
      const parsed = JSON.parse(trimmed) as Record<string, unknown>
      inboundFrames.push(parsed)
      for (const fn of listeners) fn(parsed)
    }
  })

  let closed = false
  const exit = (code: number | null): void => {
    if (closed) return
    closed = true
    ;(proc as { killed: boolean }).killed = true
    emitter.emit('close', code)
  }

  const proc = Object.assign(emitter, {
    pid,
    killed: false,
    stdin,
    stdout,
    stderr,
    kill: vi.fn(() => {
      exit(137)
      return true
    })
  }) as unknown as ChildProcessWithoutNullStreams

  return {
    proc,
    inboundFrames,
    onFrame: (handler) => listeners.push(handler),
    sendToHost: (frame) => {
      stdout.write(JSON.stringify(frame) + '\n')
    },
    exit
  }
}

describe('阶段三：DaemonSupervisor 与常驻多路复用桥接测试', () => {
  const tempDirs: string[] = []

  afterEach(() => {
    for (const dir of tempDirs.splice(0)) {
      rmSync(dir, { recursive: true, force: true })
    }
  })

  it('PythonRuntimeBridge 默认复用单一守护进程支持多会话并发、门禁唤醒、软取消与权威记忆源去重', async () => {
    const dataRoot = mkdtempSync(join(tmpdir(), 'mayi-p3-bridge-'))
    tempDirs.push(dataRoot)

    const store = new LocalAppStore(dataRoot)
    store.saveSettings({ apiKey: 'sk-test-key' })
    const sessA = store.createSession({ title: '会话A' })
    const sessB = store.createSession({ title: '会话B' })

    // 给会话 A 预置旧聊天记录（无 checkpoint.json -> 应传种子 history）；
    // 给会话 B 预置旧聊天记录 + 权威 checkpoint.json -> history 必须为空数组，杜绝双份记忆分裂！
    store.upsertMessage(sessA.id, {
      id: 'old-a',
      sessionId: sessA.id,
      role: 'user',
      text: 'A的历史种子',
      tools: [],
      createdAt: 1
    })
    store.upsertMessage(sessB.id, {
      id: 'old-b',
      sessionId: sessB.id,
      role: 'user',
      text: 'B不应重复发送的旧文本',
      tools: [],
      createdAt: 1
    })
    mkdirSync(join(sessB.workspaceDir, '.workspace', '.state'), { recursive: true })
    writeFileSync(join(sessB.workspaceDir, '.workspace', '.state', 'checkpoint.json'), '{"version":1}', 'utf8')

    let spawnCount = 0
    let fakeDaemon!: FakeDaemonChild
    const events: RendererEvent[] = []

    const bridge = new PythonRuntimeBridge(
      dataRoot,
      join(dataRoot, 'runtime', 'main.py'),
      store,
      (e) => events.push(e),
      {
        mode: 'daemon',
        daemonOptions: {
          heartbeatIntervalMs: 0,
          resolvePythonFn: () => 'python-stub',
          spawnFn: () => {
            spawnCount += 1
            fakeDaemon = createFakeDaemonChild(60000 + spawnCount)
            fakeDaemon.onFrame((frame) => {
              if (frame.op === 'turn.start') {
                const sid = String(frame.sessionId)
                const tid = String(frame.turnId)
                if (sid === sessA.id) {
                  // 会话 A 触发门禁挂起
                  fakeDaemon.sendToHost({
                    op: 'turn.event',
                    sessionId: sid,
                    turnId: tid,
                    event: {
                      type: 'gate',
                      id: 'gate_a1',
                      kind: 'plan_approval',
                      title: '确认大纲',
                      summary: '请审阅',
                      reviewFiles: ['02-plan.md']
                    }
                  })
                } else if (sid === sessB.id) {
                  // 会话 B 直接流式输出并独立完成
                  fakeDaemon.sendToHost({
                    op: 'turn.event',
                    sessionId: sid,
                    turnId: tid,
                    event: { type: 'delta', text: '会话B极速完成！' }
                  })
                  fakeDaemon.sendToHost({
                    op: 'turn.completed',
                    sessionId: sid,
                    turnId: tid,
                    status: 'ok'
                  })
                }
              } else if (frame.op === 'gate.respond') {
                const sid = String(frame.sessionId)
                const tid = String(frame.turnId)
                fakeDaemon.sendToHost({
                  op: 'turn.event',
                  sessionId: sid,
                  turnId: tid,
                  event: { type: 'delta', text: `门禁通过:${String(frame.feedback)}` }
                })
                fakeDaemon.sendToHost({
                  op: 'turn.completed',
                  sessionId: sid,
                  turnId: tid,
                  status: 'ok'
                })
              } else if (frame.op === 'turn.cancel') {
                fakeDaemon.sendToHost({
                  op: 'turn.completed',
                  sessionId: frame.sessionId,
                  turnId: frame.turnId,
                  status: 'cancelled'
                })
              } else if (frame.op === 'daemon.shutdown') {
                fakeDaemon.exit(0)
              }
            })
            queueMicrotask(() => {
              fakeDaemon.sendToHost({ op: 'daemon.ready', pid: 60001, protocolVersion: 2 })
            })
            return fakeDaemon.proc
          }
        }
      }
    )

    // 并发启动会话 A 与会话 B：只应拉起 1 个守护进程
    const turnAPromise = bridge.runTurn(sessA.id, '请规划大纲')
    const turnBPromise = bridge.runTurn(sessB.id, '请直接回答')

    await turnBPromise
    expect(spawnCount).toBe(1)
    expect(store.getSession(sessB.id).status).toBe('idle')
    expect(store.getMessages(sessB.id).at(-1)?.text).toBe('会话B极速完成！')

    // 核验记忆权威源去重：A 携带种子 history，B 已有 checkpoint.json 则 history 为 []
    const startA = fakeDaemon.inboundFrames.find((f) => f.op === 'turn.start' && f.sessionId === sessA.id)
    const startB = fakeDaemon.inboundFrames.find((f) => f.op === 'turn.start' && f.sessionId === sessB.id)
    expect((startA?.history as unknown[]).length).toBe(1)
    expect((startB?.history as unknown[]).length).toBe(0)

    // 此时会话 A 仍在等待门禁
    expect(store.getSession(sessA.id).status).toBe('waiting_gate')
    bridge.respondToGate(sessA.id, 'gate_a1', true, '同意执行')
    await turnAPromise
    expect(store.getMessages(sessA.id).at(-1)?.text).toBe('门禁通过:同意执行')
    expect(store.getSession(sessA.id).status).toBe('idle')

    // 再发起一轮并测试软取消：不杀守护进程（spawnCount 保持 1），状态平稳回到 idle
    const sessC = store.createSession({ title: '会话C' })
    const turnCPromise = bridge.runTurn(sessC.id, '长耗时任务')
    await new Promise((r) => setTimeout(r, 15))
    bridge.cancel(sessC.id)
    await turnCPromise
    expect(spawnCount).toBe(1)
    expect(store.getSession(sessC.id).status).toBe('idle')
    expect(store.getMessages(sessC.id).at(-1)?.text).toContain('任务已停止')

    await bridge.shutdown(500)
  })

  it('守护进程意外崩溃时自动收敛在途会话并指数退避自愈重拉起，超频崩溃触发熔断，停机超时兜底强杀', async () => {
    const children: FakeDaemonChild[] = []
    const killTreeSpy = vi.fn((p: { kill: () => void }) => p.kill())

    const sup = new DaemonSupervisor('D:/stub', 'D:/stub/runtime/main.py', {
      heartbeatIntervalMs: 0,
      rssRestartThresholdMb: 1000,
      maxCrashesPerMinute: 3,
      backoffScheduleMs: [20, 40],
      resolvePythonFn: () => 'python-stub',
      killTreeFn: killTreeSpy as unknown as NonNullable<import('../../src/main/daemon-supervisor').DaemonSupervisorOptions['killTreeFn']>,
      spawnFn: () => {
        const child = createFakeDaemonChild(70000 + children.length)
        children.push(child)
        child.onFrame((f) => {
          if (f.op === 'daemon.ping') {
            // 模拟高内存水位触发空闲无感滚动重启
            child.sendToHost({ op: 'daemon.pong', reqId: f.reqId, activeTurns: 0, rssMb: 1500 })
          } else if (f.op === 'daemon.shutdown' && f.reqId === 'rolling_restart') {
            child.exit(0)
          }
          // 注意：普通 shutdown('bye') 故意不退出，以验证超时 killTreeFn 兜底强杀！
        })
        queueMicrotask(() => {
          child.sendToHost({ op: 'daemon.ready', pid: child.proc.pid, protocolVersion: 2 })
        })
        return child.proc
      }
    })

    // 1. 启动在途会话，模拟第 1 个守护进程突然崩溃 (exit 1)
    const turnPromise = sup.runTurn(
      {
        sessionId: 's1',
        workspace: 'D:/ws',
        sourceDirectory: 'D:/src',
        prompt: 'hi',
        history: [],
        config: {}
      },
      () => undefined
    )
    await new Promise((r) => setTimeout(r, 10))
    expect(children).toHaveLength(1)
    children[0]?.exit(1)

    const crashedOutcome = await turnPromise
    expect(crashedOutcome.status).toBe('failed')
    expect(crashedOutcome.message).toContain('检查点已保留')

    // 等待 20ms 指数退避后应自动重拉起第 2 个守护进程
    await new Promise((r) => setTimeout(r, 60))
    expect(children).toHaveLength(2)

    // 2. 心跳上报 RSS=1500MB > 1000MB 且当前空闲 -> 触发无感滚动重启拉起第 3 个进程（不计入崩溃次数）
    await sup.ping()
    await new Promise((r) => setTimeout(r, 40))
    expect(children).toHaveLength(3)

    // 3. 连续再制造 2 次异常崩溃（累计 3 次达到 maxCrashesPerMinute=3），触发熔断保护
    children[2]?.exit(1)
    await new Promise((r) => setTimeout(r, 50))
    expect(children).toHaveLength(4)
    children[3]?.exit(1)
    await expect(sup.ensureReady()).rejects.toThrow(/安全熔断/)

    // 4. 验证停机超时整树强杀兜底
    const hungSup = new DaemonSupervisor('D:/stub', 'D:/stub/runtime/main.py', {
      heartbeatIntervalMs: 0,
      resolvePythonFn: () => 'python-stub',
      killTreeFn: killTreeSpy as unknown as NonNullable<import('../../src/main/daemon-supervisor').DaemonSupervisorOptions['killTreeFn']>,
      spawnFn: () => {
        const hung = createFakeDaemonChild(88888)
        queueMicrotask(() => hung.sendToHost({ op: 'daemon.ready', pid: 88888, protocolVersion: 2 }))
        return hung.proc
      }
    })
    await hungSup.ensureReady()
    await hungSup.shutdown(40)
    expect(killTreeSpy).toHaveBeenCalled()
  })

  it('跨语言真实联调：DaemonSupervisor 拉起真实 Python --daemon 进程完成握手、心跳测内存、轮次调度与优雅停机', async () => {
    const projectRoot = resolve(__dirname, '../..')
    const runtimeEntry = join(projectRoot, 'runtime', 'main.py')
    const wsDir = mkdtempSync(join(tmpdir(), 'mayi-real-daemon-'))
    tempDirs.push(wsDir)

    const sup = new DaemonSupervisor(projectRoot, runtimeEntry, {
      heartbeatIntervalMs: 0,
      readyTimeoutMs: 45_000
    })
    try {
      await sup.ensureReady()
      const pong = await sup.ping(5000)
      expect(pong.op).toBe('daemon.pong')
      expect(pong.activeTurns).toBe(0)
      if (process.platform === 'win32') {
        expect(typeof pong.rssMb).toBe('number')
      }

      // 空 API Key 触发快速校验失败，验证守护进程不退出且仍能响应后续心跳
      const outcome = await sup.runTurn(
        {
          sessionId: 'e2e_sess',
          workspace: wsDir,
          sourceDirectory: wsDir,
          prompt: '你好',
          history: [],
          config: { api_key: '' }
        },
        () => undefined
      )
      expect(outcome.status).toBe('failed')
      expect(outcome.message).toContain('API Key')
      expect(existsSync(runtimeEntry)).toBe(true)

      const pong2 = await sup.ping(5000)
      expect(pong2.op).toBe('daemon.pong')
    } finally {
      await sup.shutdown(3000)
    }
  }, 45_000)
})
