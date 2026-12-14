import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { extractSourceDirFromPrompt, killProcessTree, resolvePythonExecutable } from '../../src/main/runtime-bridge'
import { LocalAppStore } from '../../src/main/store'
import { resolveSafeWorkspaceFile, validateSourceDirectory } from '../../src/main/workspace-guard'

describe('Mayi Agent Plus 宿主核心单元测试', () => {
  const tempDirs: string[] = []

  afterEach(() => {
    for (const dir of tempDirs.splice(0)) {
      rmSync(dir, { recursive: true, force: true })
    }
  })

  it('能够安全拦截越界路径穿越并放行合法工作区相对路径', () => {
    const ws = mkdtempSync(join(tmpdir(), 'mayi-ws-'))
    tempDirs.push(ws)

    const valid = resolveSafeWorkspaceFile(ws, 'drafts/01-overview.md')
    expect(valid).toContain('01-overview.md')
    expect(() => resolveSafeWorkspaceFile(ws, '../../Windows/System32/cmd.exe')).toThrow(/越界访问/)
  })

  it('禁止直接挂载操作系统根目录并允许挂载真实业务子文件夹', () => {
    const bizDir = mkdtempSync(join(tmpdir(), 'mayi-src-'))
    tempDirs.push(bizDir)

    const okRes = validateSourceDirectory(bizDir)
    expect(okRes.ok).toBe(true)

    if (process.platform === 'win32') {
      expect(validateSourceDirectory('C:\\').ok).toBe(false)
      expect(validateSourceDirectory('C:\\Windows').ok).toBe(false)
    }
  })

  it('支持会话创建、五步状态初始化、消息更新及交付文件识别扫描', () => {
    const root = mkdtempSync(join(tmpdir(), 'mayi-store-'))
    tempDirs.push(root)

    const store = new LocalAppStore(root)
    const session = store.createSession({ title: '高新区标书编纂' })
    expect(session.steps).toHaveLength(5)
    expect(session.steps[0]?.id).toBe('perceive')

    mkdirSync(join(session.workspaceDir, 'deliverables'), { recursive: true })
    writeFileSync(join(session.workspaceDir, '01-requirements.md'), '# 提取要求', 'utf8')
    writeFileSync(join(session.workspaceDir, 'deliverables', '技术方案.docx'), 'fake-docx', 'utf8')

    const files = store.scanWorkspaceFiles(session.id)
    expect(files.some((f) => f.path === 'deliverables/技术方案.docx' && f.isDeliverable)).toBe(true)
    expect(files.some((f) => f.path === '01-requirements.md' && !f.isDeliverable)).toBe(true)
  })

  it('可从自然语言提示词中提取显式标注的资料目录地址', () => {
    const extracted = extractSourceDirFromPrompt('请帮我分析资料目录：D:\\project-test\\bid-docs 并生成完整方案')
    expect(extracted).toBe('D:\\project-test\\bid-docs')
  })

  it('打包态优先寻址内置便携式 Python 运行时并支持持久化热更新服务器地址', () => {
    const resRoot = mkdtempSync(join(tmpdir(), 'mayi-portable-'))
    tempDirs.push(resRoot)

    const portablePath =
      process.platform === 'win32'
        ? join(resRoot, 'python', 'python.exe')
        : join(resRoot, 'python', 'bin', 'python3')
    mkdirSync(join(resRoot, process.platform === 'win32' ? 'python' : 'python/bin'), { recursive: true })
    writeFileSync(portablePath, 'stub', 'utf8')

    const prevOverride = process.env.MAYI_PYTHON_EXECUTABLE
    delete process.env.MAYI_PYTHON_EXECUTABLE
    try {
      expect(resolvePythonExecutable(resRoot)).toBe(portablePath)
    } finally {
      if (prevOverride) process.env.MAYI_PYTHON_EXECUTABLE = prevOverride
    }

    const store = new LocalAppStore(resRoot)
    const defaults = store.getSettings()
    expect(defaults.reasoningModel).toBe('deepseek-reasoner')
    expect(defaults.visionModel).toBe('qwen3-vl-plus')

    const saved = store.saveSettings({
      reasoningModel: 'deepseek-reasoner',
      visionModel: 'qwen3-vl-plus',
      visionApiKey: 'sk-vision-demo',
      updateUrl: 'https://updates.example.com/mayi-plus/'
    })
    expect(saved.updateUrl).toBe('https://updates.example.com/mayi-plus/')
    expect(saved.visionModel).toBe('qwen3-vl-plus')
    expect(saved.visionApiKey).toBe('sk-vision-demo')
  })

  it('取消或退出时整树强杀子进程并先关闭 stdin 解除门禁线程阻塞，失败时安全回退 SIGKILL', () => {
    const endMock = vi.fn()
    const killMock = vi.fn(() => true)
    const execOkMock = vi.fn(() => ({ status: 0 }) as unknown as ReturnType<typeof import('node:child_process').spawnSync>)

    // 模拟活动中的 Python 子进程：先关闭 stdin 发送 EOF，再调用 taskkill /F /T /PID 整树回收
    killProcessTree(
      {
        pid: 43210,
        killed: false,
        kill: killMock,
        stdin: { end: endMock } as unknown as import('node:stream').Writable
      },
      execOkMock as unknown as typeof import('node:child_process').spawnSync
    )

    expect(endMock).toHaveBeenCalledTimes(1)
    if (process.platform === 'win32') {
      expect(execOkMock).toHaveBeenCalledWith(
        'taskkill',
        ['/F', '/T', '/PID', '43210'],
        expect.objectContaining({ windowsHide: true })
      )
      expect(killMock).not.toHaveBeenCalled()
    }

    // 当系统级 taskkill 返回非 0（如受限环境）时，兜底回退到 child.kill('SIGKILL')
    const execFailMock = vi.fn(() => ({ status: 1 }) as unknown as ReturnType<typeof import('node:child_process').spawnSync>)
    killProcessTree(
      {
        pid: 43210,
        killed: false,
        kill: killMock,
        stdin: { end: vi.fn() } as unknown as import('node:stream').Writable
      },
      execFailMock as unknown as typeof import('node:child_process').spawnSync
    )
    expect(killMock).toHaveBeenCalledWith('SIGKILL')
  })
})
