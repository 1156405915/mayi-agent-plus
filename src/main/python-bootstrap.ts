import { spawn, spawnSync } from 'node:child_process'
import { createWriteStream, existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import http from 'node:http'
import https from 'node:https'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'
import type { PythonRuntimeState, RendererEvent } from '../shared/protocol'
import type { LocalAppStore } from './store'

export const PYTHON_RUNTIME_PACK_VERSION = 'v1'
export const DEFAULT_RUNTIME_BASE_URL = 'http://124.221.239.20:8090/mayi-updates/'

/**
 * 按当前操作系统与 CPU 架构生成标准化的 Python 底座压缩包文件名。
 */
export function getPythonRuntimeArchiveName(
  platform: NodeJS.Platform = process.platform,
  arch: string = process.arch,
  packVersion: string = PYTHON_RUNTIME_PACK_VERSION
): string {
  return `python-runtime-${platform}-${arch}-${packVersion}.tar.gz`
}

/**
 * 解析独立于应用安装目录之外的 AppData Python 运行时缓存目录。
 * Windows 下固定置于纯英文路径 `%LOCALAPPDATA%\mayi-agent-plus\python-runtime\v1`，
 * 既彻底规避中文用户名/空格导致的 C++ 动态库加载异常，又保证 NSIS 热更新覆盖安装主程序时永不误删 Python 环境。
 */
export function resolveManagedPythonDir(
  customCacheRoot?: string,
  packVersion: string = PYTHON_RUNTIME_PACK_VERSION
): string {
  if (customCacheRoot) {
    return join(resolve(customCacheRoot), 'python-runtime', packVersion)
  }
  if (process.platform === 'win32') {
    const localAppData = process.env.LOCALAPPDATA || join(homedir(), 'AppData', 'Local')
    return join(localAppData, 'mayi-agent-plus', 'python-runtime', packVersion)
  }
  return join(homedir(), '.mayi-agent-plus', 'python-runtime', packVersion)
}

/**
 * 若 AppData 托管的独立 Python 运行时已完成解压与完整性自检（存在 `.ready-stamp.json`），返回其解释器绝对路径；否则返回 null。
 */
export function getReadyManagedPythonExecutable(
  customCacheRoot?: string,
  packVersion: string = PYTHON_RUNTIME_PACK_VERSION
): string | null {
  const runtimeDir = resolveManagedPythonDir(customCacheRoot, packVersion)
  const stampFile = join(runtimeDir, '.ready-stamp.json')
  const exePath =
    process.platform === 'win32' ? join(runtimeDir, 'python.exe') : join(runtimeDir, 'bin', 'python3')
  if (existsSync(stampFile) && existsSync(exePath)) {
    return exePath
  }
  return null
}

/**
 * 解析 Python 运行时底座包下载源根地址（优先用户设置 updateUrl -> 环境变量 -> 安装包 app-update.yml -> 默认服务器）。
 */
export function resolveRuntimeFeedBaseUrl(
  store: LocalAppStore,
  resourcesPath: string,
  isPackaged: boolean
): string {
  const configured = (store.getSettings().updateUrl || process.env.MAYI_UPDATE_URL || '').trim()
  if (configured) {
    return configured.endsWith('/') ? configured : `${configured}/`
  }
  if (isPackaged) {
    const appUpdateYml = join(resourcesPath, 'app-update.yml')
    if (existsSync(appUpdateYml)) {
      try {
        const yml = readFileSync(appUpdateYml, 'utf8')
        const m = yml.match(/^\s*url:\s*['"]?([^\r\n'"]+)['"]?\s*$/m)
        if (m?.[1]?.trim()) {
          const u = m[1].trim()
          return u.endsWith('/') ? u : `${u}/`
        }
      } catch {
        // 忽略解析异常并回退默认地址
      }
    }
  }
  return DEFAULT_RUNTIME_BASE_URL
}

export interface PythonBootstrapOptions {
  isPackaged?: boolean
  projectRoot: string
  resourcesPath?: string
  cacheRoot?: string
  packVersion?: string
  downloadFn?: (
    url: string,
    destFile: string,
    onProgress: (transferredBytes: number, totalBytes: number, speedBytesPerSec: number) => void
  ) => Promise<void>
  extractFn?: (archiveFile: string, destDir: string) => Promise<void>
  verifyFn?: (pythonExe: string) => boolean
  onReady?: (pythonExe: string) => void
}

/**
 * “壳肉分离” Python 运行时按需下载与初始化引导服务：
 * - 70MB 轻量主安装包不再捆绑 1.46 万个零散 Python 库文件，使客户端版本热更新从 5 分钟降至 3~5 秒；
 * - 首次在纯净客户电脑启动时，自动从自有 Nginx 服务器流式拉取 `python-runtime-*.tar.gz`，
 *   调用系统原生 `bsdtar` 高速解压至 `%LOCALAPPDATA%\mayi-agent-plus\python-runtime\v1` 并自检落盘印章；
 * - 后续所有版本升级直接秒级命中已就绪的 AppData 运行时，终身免重复下载。
 */
export class PythonRuntimeBootstrapService {
  private readonly isPackaged: boolean
  private readonly projectRoot: string
  private readonly resourcesPath: string
  private readonly cacheRoot?: string
  private readonly packVersion: string
  private readonly downloadFn: NonNullable<PythonBootstrapOptions['downloadFn']>
  private readonly extractFn: NonNullable<PythonBootstrapOptions['extractFn']>
  private readonly verifyFn: NonNullable<PythonBootstrapOptions['verifyFn']>
  private readonly onReady?: (pythonExe: string) => void

  private state: PythonRuntimeState
  private inflight: Promise<string> | null = null

  constructor(
    private readonly store: LocalAppStore,
    private readonly broadcast: (event: RendererEvent) => void,
    options: PythonBootstrapOptions
  ) {
    this.isPackaged = options.isPackaged ?? false
    this.projectRoot = options.projectRoot
    this.resourcesPath = options.resourcesPath ?? options.projectRoot
    this.cacheRoot = options.cacheRoot
    this.packVersion = options.packVersion ?? PYTHON_RUNTIME_PACK_VERSION
    this.downloadFn = options.downloadFn ?? downloadFileWithProgress
    this.extractFn = options.extractFn ?? extractTarGzNative
    this.verifyFn = options.verifyFn ?? verifyExtractedPython
    this.onReady = options.onReady

    const existing = this.detectImmediatePython()
    this.state = existing
      ? {
          status: 'ready',
          runtimeVersion: this.packVersion,
          percent: 100,
          pythonPath: existing
        }
      : {
          status: 'checking',
          runtimeVersion: this.packVersion,
          percent: 0
        }
  }

  /**
   * 获取当前 Python 运行时初始化状态快照。
   */
  getState(): PythonRuntimeState {
    return { ...this.state }
  }

  /**
   * 快速探测本机是否已有立即可用的受控 Python 解释器（AppData 已初始化环境、兼容内置目录或开发态 .venv）。
   */
  detectImmediatePython(): string | null {
    if (process.env.MAYI_PYTHON_EXECUTABLE && existsSync(process.env.MAYI_PYTHON_EXECUTABLE)) {
      return process.env.MAYI_PYTHON_EXECUTABLE
    }
    const managed = getReadyManagedPythonExecutable(this.cacheRoot, this.packVersion)
    if (managed) return managed

    const bundled =
      process.platform === 'win32'
        ? join(this.projectRoot, 'python', 'python.exe')
        : join(this.projectRoot, 'python', 'bin', 'python3')
    if (existsSync(bundled)) return bundled

    if (!this.isPackaged) {
      const rel = process.platform === 'win32' ? join('.venv', 'Scripts', 'python.exe') : join('.venv', 'bin', 'python')
      for (const cand of [join(this.projectRoot, rel), join(resolve(this.projectRoot, '..', 'mayi-agent'), rel)]) {
        if (existsSync(cand)) return cand
      }
    }
    return null
  }

  /**
   * 确保 Python 运行时已就绪（若尚未初始化则自动执行下载 -> 临时目录解压 -> 隔离自检 -> 原子重命名启用）。
   * 多处并发调用共享同一个 Promise，绝不重复下载。
   */
  async ensureReady(): Promise<string> {
    const immediate = this.detectImmediatePython()
    if (immediate) {
      if (this.state.status !== 'ready' || this.state.pythonPath !== immediate) {
        this.updateState({ status: 'ready', percent: 100, pythonPath: immediate, errorMessage: undefined })
      }
      return immediate
    }

    if (this.inflight) return this.inflight
    this.inflight = this.performBootstrap()
    try {
      return await this.inflight
    } finally {
      this.inflight = null
    }
  }

  private updateState(patch: Partial<PythonRuntimeState>): void {
    this.state = {
      ...this.state,
      ...patch,
      runtimeVersion: this.packVersion
    }
    this.broadcast({ type: 'runtime.status', state: this.getState() })
  }

  private async performBootstrap(): Promise<string> {
    const baseUrl = resolveRuntimeFeedBaseUrl(this.store, this.resourcesPath, this.isPackaged)
    const archiveName = getPythonRuntimeArchiveName(process.platform, process.arch, this.packVersion)
    const downloadUrl = `${baseUrl}${archiveName}`

    const targetDir = resolveManagedPythonDir(this.cacheRoot, this.packVersion)
    const parentDir = resolve(targetDir, '..')
    mkdirSync(parentDir, { recursive: true })

    const archiveFile = join(parentDir, archiveName)
    const partFile = `${archiveFile}.${process.pid}.part`
    const stagingDir = `${targetDir}.staging-${process.pid}`

    this.updateState({
      status: 'downloading',
      percent: 0,
      transferredMb: 0,
      totalMb: undefined,
      speedMbPerSec: undefined,
      sourceUrl: downloadUrl,
      errorMessage: undefined
    })

    let lastUiEmit = 0
    try {
      if (!existsSync(archiveFile)) {
        rmSync(partFile, { force: true })
        await this.downloadFn(downloadUrl, partFile, (transferred, total, speed) => {
          const now = Date.now()
          if (now - lastUiEmit < 120 && transferred < total) return
          lastUiEmit = now
          const transferredMb = Math.round((transferred / 1024 / 1024) * 10) / 10
          const totalMb = total > 0 ? Math.round((total / 1024 / 1024) * 10) / 10 : undefined
          const percent = total > 0 ? Math.min(99.9, Math.round((transferred / total) * 1000) / 10) : 0
          const speedMbPerSec = speed > 0 ? Math.round((speed / 1024 / 1024) * 10) / 10 : undefined
          this.updateState({
            status: 'downloading',
            percent,
            transferredMb,
            totalMb,
            speedMbPerSec,
            sourceUrl: downloadUrl
          })
        })
        renameSync(partFile, archiveFile)
      }

      this.updateState({
        status: 'extracting',
        percent: 100,
        sourceUrl: downloadUrl,
        errorMessage: undefined
      })

      rmSync(stagingDir, { recursive: true, force: true })
      mkdirSync(stagingDir, { recursive: true })
      await this.extractFn(archiveFile, stagingDir)

      const stagedExe =
        process.platform === 'win32' ? join(stagingDir, 'python.exe') : join(stagingDir, 'bin', 'python3')
      if (!existsSync(stagedExe) || !this.verifyFn(stagedExe)) {
        throw new Error('解压后的 Python 运行时完整性自检未通过，压缩包可能已损坏')
      }

      writeFileSync(
        join(stagingDir, '.ready-stamp.json'),
        JSON.stringify({ version: this.packVersion, installedAt: Date.now(), sourceUrl: downloadUrl }),
        'utf8'
      )

      rmSync(targetDir, { recursive: true, force: true })
      renameSync(stagingDir, targetDir)
      // 部署成功后立即清理百兆压缩包，节省用户 C 盘空间
      rmSync(archiveFile, { force: true })

      const finalExe =
        process.platform === 'win32' ? join(targetDir, 'python.exe') : join(targetDir, 'bin', 'python3')
      this.updateState({
        status: 'ready',
        percent: 100,
        pythonPath: finalExe,
        errorMessage: undefined
      })
      this.onReady?.(finalExe)
      return finalExe
    } catch (err) {
      rmSync(partFile, { force: true })
      rmSync(stagingDir, { recursive: true, force: true })
      // 若解压校验失败，一并清掉可能残缺的归档文件以便下次重试重新拉取
      rmSync(archiveFile, { force: true })
      const msg = err instanceof Error ? err.message : String(err)
      this.updateState({
        status: 'error',
        errorMessage: `引擎初始化失败：${msg}`
      })
      throw err
    }
  }
}

/**
 * 支持 301/302/307/308 自动跳转与实时速率统计的流式 HTTP/HTTPS 文件下载器。
 */
function downloadFileWithProgress(
  url: string,
  destFile: string,
  onProgress: (transferredBytes: number, totalBytes: number, speedBytesPerSec: number) => void,
  redirectDepth = 0
): Promise<void> {
  if (redirectDepth > 5) {
    return Promise.reject(new Error('下载重定向次数过多'))
  }
  return new Promise<void>((resolveDownload, rejectDownload) => {
    const client = url.startsWith('https:') ? https : http
    const req = client.get(url, { timeout: 30_000 }, (res) => {
      const code = res.statusCode || 0
      if ([301, 302, 303, 307, 308].includes(code) && res.headers.location) {
        res.resume()
        const nextUrl = new URL(res.headers.location, url).toString()
        downloadFileWithProgress(nextUrl, destFile, onProgress, redirectDepth + 1).then(
          resolveDownload,
          rejectDownload
        )
        return
      }
      if (code !== 200) {
        res.resume()
        rejectDownload(
          new Error(
            code === 404
              ? `服务器未找到引擎底座包 (HTTP 404: ${url})，请确认已将 python-runtime 压缩包上传至更新目录`
              : `下载引擎包失败 (HTTP ${code})`
          )
        )
        return
      }

      const totalBytes = Number.parseInt(String(res.headers['content-length'] || '0'), 10) || 0
      let transferred = 0
      const startedAt = Date.now()
      const fileStream = createWriteStream(destFile)

      res.on('data', (chunk: Buffer) => {
        transferred += chunk.length
        const elapsedSec = Math.max(0.1, (Date.now() - startedAt) / 1000)
        onProgress(transferred, totalBytes, transferred / elapsedSec)
      })

      res.pipe(fileStream)

      fileStream.on('finish', () => {
        fileStream.close(() => resolveDownload())
      })

      const fail = (err: Error): void => {
        fileStream.destroy()
        rejectDownload(err)
      }
      res.on('error', fail)
      fileStream.on('error', fail)
    })

    req.on('timeout', () => {
      req.destroy(new Error('连接引擎下载服务器超时 (30s)'))
    })
    req.on('error', rejectDownload)
  })
}

/**
 * 调用操作系统内置的 C 原生 `tar`（Windows 10/11 自带 `System32\tar.exe`）极速解压 `.tar.gz`。
 */
function extractTarGzNative(archiveFile: string, destDir: string): Promise<void> {
  return new Promise<void>((resolveExtract, rejectExtract) => {
    const tarBin = process.platform === 'win32' ? 'tar.exe' : 'tar'
    const child = spawn(tarBin, ['-xzf', archiveFile, '-C', destDir], {
      windowsHide: true,
      stdio: ['ignore', 'ignore', 'pipe']
    })
    let stderr = ''
    child.stderr.on('data', (d: Buffer) => {
      stderr += d.toString('utf8')
    })
    child.on('error', (err) => {
      rejectExtract(new Error(`调用系统 tar 解压失败: ${err.message}`))
    })
    child.on('close', (code) => {
      if (code === 0) {
        resolveExtract()
      } else {
        rejectExtract(new Error(`解压引擎包异常退出 (code=${code}): ${stderr.trim().slice(-300)}`))
      }
    })
  })
}

/**
 * 在 `-I` 隔离模式下快速核验解压后的 Python 核心解释器与关键 C 扩展可正常导入。
 */
function verifyExtractedPython(pythonExe: string): boolean {
  const res = spawnSync(
    pythonExe,
    ['-I', '-c', 'import sys, sqlite3, docx, openpyxl, PIL, pypdfium2; print("READY")'],
    {
      encoding: 'utf8',
      timeout: 20_000,
      windowsHide: true
    }
  )
  return res.status === 0 && (res.stdout || '').includes('READY')
}
