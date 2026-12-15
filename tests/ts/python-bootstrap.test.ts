import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import http from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  getPythonRuntimeArchiveName,
  getReadyManagedPythonExecutable,
  PythonRuntimeBootstrapService
} from '../../src/main/python-bootstrap'
import { LocalAppStore } from '../../src/main/store'
import type { PythonRuntimeStatusKind, RendererEvent } from '../../src/shared/protocol'

describe('壳肉分离：PythonRuntimeBootstrapService 按需下载解压与永久复用测试', () => {
  const tempDirs: string[] = []
  const servers: http.Server[] = []

  afterEach(async () => {
    for (const srv of servers.splice(0)) {
      await new Promise<void>((r) => srv.close(() => r()))
    }
    for (const dir of tempDirs.splice(0)) {
      rmSync(dir, { recursive: true, force: true })
    }
  })

  it('纯净客户机首次启动自动从 HTTP 源流式下载并调用系统 tar 解压至独立缓存区，后续升级零下载直接复用', async () => {
    const root = mkdtempSync(join(tmpdir(), 'mayi-boot-'))
    tempDirs.push(root)

    // 1. 准备一个真实的微型 tar.gz 底座包供本地 HTTP 服务器分发
    const fakePySrc = join(root, 'fake-py-src')
    const exeRel = process.platform === 'win32' ? 'python.exe' : 'bin/python3'
    mkdirSync(join(fakePySrc, process.platform === 'win32' ? '.' : 'bin'), { recursive: true })
    writeFileSync(join(fakePySrc, exeRel), 'MOCK_PYTHON_BINARY_PAYLOAD', 'utf8')

    const archiveName = getPythonRuntimeArchiveName(process.platform, process.arch, 'v1')
    const archiveOnServer = join(root, archiveName)
    const tarBin = process.platform === 'win32' ? 'tar.exe' : 'tar'
    const packRes = spawnSync(tarBin, ['-czf', archiveOnServer, '-C', fakePySrc, '.'])
    expect(packRes.status).toBe(0)

    let requestCount = 0
    const archiveBytes = readFileSync(archiveOnServer)
    const srv = http.createServer((req, res) => {
      requestCount += 1
      if (req.url === `/mayi-updates/${archiveName}`) {
        res.writeHead(200, {
          'Content-Type': 'application/gzip',
          'Content-Length': String(archiveBytes.length)
        })
        res.end(archiveBytes)
      } else {
        res.writeHead(404)
        res.end('Not Found')
      }
    })
    servers.push(srv)
    await new Promise<void>((r) => srv.listen(0, '127.0.0.1', () => r()))
    const port = (srv.address() as { port: number }).port

    const store = new LocalAppStore(join(root, 'app-data'))
    // 先故意填一个错误路径验证 404 错误提示与恢复能力
    store.saveSettings({ updateUrl: `http://127.0.0.1:${port}/wrong-path/` })

    const observedStatuses: PythonRuntimeStatusKind[] = []
    const onReadySpy = vi.fn()
    const cacheRoot = join(root, 'local-appdata-cache')
    const emptyProjectRoot = join(root, 'installed-app-resources')
    mkdirSync(emptyProjectRoot, { recursive: true })

    const bootstrap = new PythonRuntimeBootstrapService(
      store,
      (evt: RendererEvent) => {
        if (evt.type === 'runtime.status') {
          observedStatuses.push(evt.state.status)
        }
      },
      {
        isPackaged: true,
        projectRoot: emptyProjectRoot,
        resourcesPath: emptyProjectRoot,
        cacheRoot,
        packVersion: 'v1',
        verifyFn: (pyPath) => existsSync(pyPath) && readFileSync(pyPath, 'utf8') === 'MOCK_PYTHON_BINARY_PAYLOAD',
        onReady: onReadySpy
      }
    )

    expect(bootstrap.getState().status).toBe('checking')
    await expect(bootstrap.ensureReady()).rejects.toThrow(/404/)
    expect(bootstrap.getState().status).toBe('error')

    // 2. 修正服务器地址后一键重试初始化：流式下载 -> 原生 tar 解压 -> 落盘印章 -> 清理压缩包
    store.saveSettings({ updateUrl: `http://127.0.0.1:${port}/mayi-updates/` })
    observedStatuses.length = 0
    const readyExe = await bootstrap.ensureReady()

    expect(existsSync(readyExe)).toBe(true)
    expect(getReadyManagedPythonExecutable(cacheRoot, 'v1')).toBe(readyExe)
    expect(observedStatuses).toContain('downloading')
    expect(observedStatuses).toContain('extracting')
    expect(observedStatuses.at(-1)).toBe('ready')
    expect(onReadySpy).toHaveBeenCalledWith(readyExe)
    // 解压成功后临时 .tar.gz 必须已被自动删除以节省客户磁盘空间
    expect(existsSync(join(cacheRoot, 'python-runtime', archiveName))).toBe(false)

    // 3. 模拟软件升级至 v0.2.1 后再次启动：0 网络请求、直接命中 AppData 已就绪的运行时
    const prevReqs = requestCount
    const bootstrapAfterAppUpgrade = new PythonRuntimeBootstrapService(store, () => undefined, {
      isPackaged: true,
      projectRoot: emptyProjectRoot,
      resourcesPath: emptyProjectRoot,
      cacheRoot,
      packVersion: 'v1'
    })
    expect(bootstrapAfterAppUpgrade.getState().status).toBe('ready')
    expect(await bootstrapAfterAppUpgrade.ensureReady()).toBe(readyExe)
    expect(requestCount).toBe(prevReqs)
  })
})
