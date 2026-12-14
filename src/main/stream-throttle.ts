import type { ChatMessage } from '../shared/protocol'

/**
 * 流式消息双层节流参数：UI 推送间隔与磁盘持久化间隔（毫秒）。
 */
export interface StreamThrottleOptions {
  uiIntervalMs?: number
  diskIntervalMs?: number
}

/**
 * 流式助手消息的双层节流汇聚器（阶段一：消灭每个 delta 分片都同步全量写盘的主线程卡顿）。
 *
 * - 第一层：UI 推送按 `uiIntervalMs`（默认 40ms）合并，打字机效果依旧顺滑，又不会塞满渲染进程 IPC 队列；
 * - 第二层：磁盘写入按 `diskIntervalMs`（默认 400ms）节流，长回复期间写盘次数下降 95% 以上；
 * - 门禁、结果、错误、进程退出等关键节点调用 `flush()` 立即同步推送并落盘，保证零丢字。
 *
 * 注意：磁盘写入仍走调用方提供的同步持久化函数（带原子替换），以避免与其他同步 upsert
 * 之间出现异步“读-改-写”竞态覆盖；节流本身已把写盘频率压到可忽略水平。
 */
export class ThrottledMessageSink {
  private readonly uiIntervalMs: number
  private readonly diskIntervalMs: number
  private uiTimer: ReturnType<typeof setTimeout> | null = null
  private diskTimer: ReturnType<typeof setTimeout> | null = null
  private latest: ChatMessage | null = null
  private disposed = false

  constructor(
    private readonly persist: (message: ChatMessage) => void,
    private readonly emit: (message: ChatMessage) => void,
    options: StreamThrottleOptions = {}
  ) {
    this.uiIntervalMs = options.uiIntervalMs ?? 40
    this.diskIntervalMs = options.diskIntervalMs ?? 400
  }

  /**
   * 生成脱离引用的消息快照，防止后续流式追加修改已经投递给渲染层或磁盘的对象。
   */
  private snapshot(message: ChatMessage): ChatMessage {
    return { ...message, tools: [...message.tools] }
  }

  /**
   * 标记消息有新的流式增量；在各自节流窗口内只安排一次 UI 推送与一次磁盘写入。
   */
  touch(message: ChatMessage): void {
    if (this.disposed) return
    this.latest = message
    if (!this.uiTimer) {
      this.uiTimer = setTimeout(() => {
        this.uiTimer = null
        if (this.latest) this.emit(this.snapshot(this.latest))
      }, this.uiIntervalMs)
    }
    if (!this.diskTimer) {
      this.diskTimer = setTimeout(() => {
        this.diskTimer = null
        if (this.latest) this.persist(this.snapshot(this.latest))
      }, this.diskIntervalMs)
    }
  }

  /**
   * 取消所有挂起的节流定时器，并立即同步推送与落盘最新消息（用于门禁/终态/退出等关键节点）。
   */
  flush(message?: ChatMessage): void {
    if (message) this.latest = message
    this.clearTimers()
    if (!this.latest) return
    const snap = this.snapshot(this.latest)
    this.persist(snap)
    this.emit(snap)
  }

  /**
   * 结束本轮流式会话：先强制 flush，之后的 touch 调用全部忽略，避免进程退出后定时器写回陈旧数据。
   */
  dispose(): void {
    if (this.disposed) return
    this.flush()
    this.disposed = true
  }

  /**
   * 清理两层节流定时器。
   */
  private clearTimers(): void {
    if (this.uiTimer) {
      clearTimeout(this.uiTimer)
      this.uiTimer = null
    }
    if (this.diskTimer) {
      clearTimeout(this.diskTimer)
      this.diskTimer = null
    }
  }
}
