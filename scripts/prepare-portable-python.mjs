import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const venvDir = join(root, '.venv')
const pyvenvCfgPath = join(venvDir, 'pyvenv.cfg')
const requirementsPath = join(root, 'runtime', 'requirements.txt')
const outPythonDir = join(root, 'build-python')
const stampPath = join(outPythonDir, '.portable-stamp.json')

// 排除桌面端永不使用的标准库目录（特别是 venv 内嵌的未签名 nt/python.exe 与 pythonw.exe 空壳启动器）。
const EXCLUDED_STDLIB_DIRS = [
  'test',
  'tests',
  'idlelib',
  'tkinter',
  'turtledemo',
  'ensurepip',
  'venv',
  'lib2to3',
  '__pycache__'
]

// 严格限定在 site-packages 顶层匹配的构建期工具与桌面端闲置重型包（绝不误伤子包内的同名模块）。
const TOP_LEVEL_SITE_EXCLUDE_RE =
  /^(?:pip|setuptools|wheel|_distutils_hack|pkg_resources|pythonwin|win32comext|_sounddevice_data|sounddevice|grpc|grpcio)(?:[-._]|$)/i

/**
 * 从 .venv/pyvenv.cfg 解析底层独立 CPython 发行版根目录。
 */
function resolveBaseCpythonHome() {
  if (!existsSync(pyvenvCfgPath)) {
    throw new Error('未找到 .venv/pyvenv.cfg，请先运行 pnpm setup:python 初始化开发环境。')
  }
  const cfgText = readFileSync(pyvenvCfgPath, 'utf8')
  const homeMatch = cfgText.match(/^home\s*=\s*(.+)$/m)
  if (!homeMatch) {
    throw new Error('无法从 .venv/pyvenv.cfg 解析 home 路径。')
  }
  const homeDir = homeMatch[1].trim()
  if (!existsSync(homeDir)) {
    throw new Error(`底层 Python 目录不存在: ${homeDir}`)
  }
  return homeDir
}

/**
 * Windows 下优先使用多线程 robocopy 极速复制上万个 Python 小文件（约 8~15 秒完成）；其他平台走 cpSync。
 */
function fastCopyTree(srcDir, dstDir, excludeDirNames) {
  mkdirSync(dstDir, { recursive: true })
  if (process.platform === 'win32') {
    const args = [
      srcDir,
      dstDir,
      '/E',
      '/MT:16',
      '/NFL',
      '/NDL',
      '/NJH',
      '/NJS',
      '/NP',
      '/XD',
      ...excludeDirNames,
      '/XF',
      '*.pyc',
      '*.pdb',
      '*.pyi'
    ]
    const res = spawnSync('robocopy', args, { encoding: 'utf8' })
    // robocopy 退出码 0~7 均代表复制成功（含新文件复制），>=8 才是错误。
    if (res.status === null || res.status >= 8) {
      throw new Error(`robocopy 复制失败 (code=${res.status}):\n${res.stderr || res.stdout}`)
    }
    return
  }

  const excluded = new Set(excludeDirNames)
  cpSync(srcDir, dstDir, {
    recursive: true,
    filter: (src) => {
      const base = src.replace(/\\/g, '/').split('/').pop() || ''
      return !excluded.has(base) && !base.endsWith('.pyc') && !base.endsWith('.pdb') && !base.endsWith('.pyi')
    }
  })
}

/**
 * 递归清理便携运行时内除根级主解释器 `python.exe` 以外的一切附属无签名 `.exe`
 * （如 `pythonw.exe`、`win32/pythonservice.exe`、`Pythonwin.exe`、`distlib/*.exe` 等），
 * 杜绝客户机 Windows 11 智能应用控制与企业杀毒软件误报拦截。
 */
function pruneAuxiliaryExecutables(baseDir, allowedExeFullPath) {
  if (process.platform !== 'win32') return []
  const removed = []
  const allowedLower = resolve(allowedExeFullPath).toLowerCase()

  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        walk(full)
      } else if (entry.isFile() && entry.name.toLowerCase().endsWith('.exe')) {
        if (resolve(full).toLowerCase() !== allowedLower) {
          rmSync(full, { force: true })
          removed.push(relative(baseDir, full).replace(/\\/g, '/'))
        }
      }
    }
  }

  walk(baseDir)
  return removed
}

/**
 * 统计目录总体积（MB），用于构建日志直观展示瘦身成果。
 */
function measureDirectoryMb(baseDir) {
  let totalBytes = 0
  const walk = (dir) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        walk(full)
      } else if (entry.isFile()) {
        totalBytes += statSync(full).size
      }
    }
  }
  if (existsSync(baseDir)) walk(baseDir)
  return Math.round((totalBytes / 1024 / 1024) * 10) / 10
}

/**
 * 组装零外部路径依赖、零冗余无签名附属 `.exe` 的可重定位便携式 Python 运行时目录（build-python/），
 * 使打包后的安装包在任何未安装 Python 的纯净客户电脑上安全开箱即用。
 */
export function buildPortablePython() {
  const reqHash = createHash('sha256').update(readFileSync(requirementsPath)).digest('hex')
  const expectedStamp = JSON.stringify({ version: 3, platform: process.platform, reqHash })
  const targetExe =
    process.platform === 'win32' ? join(outPythonDir, 'python.exe') : join(outPythonDir, 'bin', 'python3')

  if (existsSync(targetExe) && existsSync(stampPath) && readFileSync(stampPath, 'utf8') === expectedStamp) {
    console.log('[PortablePython] 便携式 Python 运行时缓存已就绪（v3 净化版），跳过重复复制。')
    return
  }

  const baseHome = resolveBaseCpythonHome()
  console.log(`[PortablePython] 正在从 ${baseHome} 高速构建离线可重定位 Python 运行时（v3 安全瘦身版）...`)
  rmSync(outPythonDir, { recursive: true, force: true })

  // 1. 复制独立 CPython 解释器与精简标准库
  fastCopyTree(baseHome, outPythonDir, EXCLUDED_STDLIB_DIRS)

  // 2. 将 .venv 中已验证的第三方依赖合并注入便携式运行时的 site-packages
  const venvSitePackages =
    process.platform === 'win32'
      ? join(venvDir, 'Lib', 'site-packages')
      : join(venvDir, 'lib', 'python3.12', 'site-packages')
  const targetSitePackages =
    process.platform === 'win32'
      ? join(outPythonDir, 'Lib', 'site-packages')
      : join(outPythonDir, 'lib', 'python3.12', 'site-packages')

  if (!existsSync(venvSitePackages)) {
    throw new Error(`未找到虚拟环境依赖目录: ${venvSitePackages}`)
  }

  fastCopyTree(venvSitePackages, targetSitePackages, ['__pycache__', 'tests', 'test'])

  // 3. 清理顶层无需随客户端分发的构建工具包与闲置第三方二进制包
  for (const entry of readdirSync(targetSitePackages)) {
    if (TOP_LEVEL_SITE_EXCLUDE_RE.test(entry)) {
      rmSync(join(targetSitePackages, entry), { recursive: true, force: true })
    }
  }
  rmSync(join(outPythonDir, 'Scripts'), { recursive: true, force: true })

  if (process.platform === 'win32') {
    // 移除 SQLAlchemy 可选无签名 Cython .pyd，强制走同目录内置纯 Python 实现，兼容 Windows 11 智能应用控制
    const saDir = join(targetSitePackages, 'sqlalchemy')
    if (existsSync(saDir)) {
      for (const sub of ['engine', 'sql', 'util', 'cyextension']) {
        const dir = join(saDir, sub)
        if (!existsSync(dir)) continue
        for (const name of readdirSync(dir)) {
          if (name.endsWith('.pyd')) rmSync(join(dir, name), { force: true })
        }
      }
    }

    // 移除 OpenCV 附带的近 40MB 视频流编解码库（opencv_videoio_ffmpeg*.dll，二维图像与 RapidOCR 完全不用）
    const cv2Dir = join(targetSitePackages, 'cv2')
    if (existsSync(cv2Dir)) {
      for (const name of readdirSync(cv2Dir)) {
        if (/^opencv_videoio_ffmpeg.*\.dll$/i.test(name)) {
          rmSync(join(cv2Dir, name), { force: true })
        }
      }
    }
  }

  // 4. 全树清扫除根级 python.exe 以外的所有无签名附属 .exe，并移除 pyvenv.cfg 确保 100% 相对寻址
  const removedExes = pruneAuxiliaryExecutables(outPythonDir, targetExe)
  if (removedExes.length > 0) {
    console.log(`[PortablePython] 已清除 ${removedExes.length} 个闲置附属 .exe: ${removedExes.join(', ')}`)
  }
  rmSync(join(outPythonDir, 'pyvenv.cfg'), { force: true })

  // 5. 使用 -I（隔离宿主环境变量）实测验证全部核心引擎、薄内核常驻守护、AgentScope 与 RapidOCR/cv2 均能独立工作
  const probe = [
    'import sys, cv2, docx, legacy_doc, markdown_it, numpy, onnxruntime, openpyxl, PIL, pypdf, pypdfium2, rapidocr_onnxruntime, sqlite3, xlrd',
    fRootInjection(root),
    'import runtime.orchestrator, runtime.daemon, packages.doc_engine.parser, packages.doc_engine.docx_builder, packages.doc_engine.qingtian_auditor, packages.doc_engine.similarity_radar, packages.doc_engine.blueprint_reader, packages.doc_engine.vector_canvas, packages.doc_engine.fts_index',
    'img = numpy.full((48, 120, 3), 255, dtype=numpy.uint8); gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY); assert gray.shape == (48, 120)',
    'print("PORTABLE_OK:" + sys.executable)'
  ].join('; ')
  const res = spawnSync(targetExe, ['-I', '-c', probe], { encoding: 'utf8' })
  if (res.status !== 0) {
    rmSync(outPythonDir, { recursive: true, force: true })
    throw new Error(`便携式 Python 独立性自检失败:\n${res.stderr || res.stdout}`)
  }

  writeFileSync(stampPath, expectedStamp, 'utf8')
  const totalMb = measureDirectoryMb(outPythonDir)
  console.log(`[PortablePython] 构建并自检通过 (${totalMb} MB): ${res.stdout.trim()}`)
}

/**
 * 生成供 `-I` 隔离自检脚本挂载当前工程根目录的 Python 语句片段。
 */
function fRootInjection(projectRoot) {
  return `sys.path.insert(0, ${JSON.stringify(projectRoot)})`
}

if (process.argv[1] && resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url))) {
  buildPortablePython()
}
