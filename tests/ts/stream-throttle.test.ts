import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage } from '../../src/shared/protocol'
import { ThrottledMessageSink } from '../../src/main/stream-throttle'

/**
 * 构造一条用于流式节流测试的空助手消息。
 */
function makeMsg(): ChatMessage {
  return { id: 'm1', sessionId: 's1', role: 'assistant', text: '', tools: [], createdAt: 0 }
}

describe('阶段一：流式消息双层节流', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('500 个 delta 分片仅触发少量 UI 推送与磁盘写入，flush 后内容零丢失', () => {
    vi.useFakeTimers()
    const persist = vi.fn()
    const emit = vi.fn()
    const sink = new ThrottledMessageSink(persist, emit, { uiIntervalMs: 40, diskIntervalMs: 400 })
    const msg = makeMsg()

    // 模拟 2 秒内均匀到达 500 个 delta（每 4ms 一个）
    for (let i = 0; i < 500; i++) {
      msg.text += '字'
      sink.touch(msg)
      vi.advanceTimersByTime(4)
    }
    expect(persist.mock.calls.length).toBeLessThanOrEqual(6)
    expect(emit.mock.calls.length).toBeLessThanOrEqual(52)
    expect(emit.mock.calls.length).toBeGreaterThan(10)

    sink.dispose()
    const lastPersisted = persist.mock.calls.at(-1)?.[0] as ChatMessage
    const lastEmitted = emit.mock.calls.at(-1)?.[0] as ChatMessage
    expect(lastPersisted.text).toHaveLength(500)
    expect(lastEmitted.text).toHaveLength(500)

    // dispose 之后的 touch 不应再产生任何写盘
    const before = persist.mock.calls.length
    sink.touch(msg)
    vi.advanceTimersByTime(1000)
    expect(persist.mock.calls.length).toBe(before)
  })

  it('投递出去的是快照，后续追加不会篡改已推送对象', () => {
    vi.useFakeTimers()
    const emitted: ChatMessage[] = []
    const sink = new ThrottledMessageSink(() => undefined, (m) => emitted.push(m))
    const msg = makeMsg()
    msg.text = 'A'
    sink.flush(msg)
    msg.text = 'AB'
    expect(emitted[0]?.text).toBe('A')
  })
})
