import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, rmSync, statSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildPortablePython } from './prepare-portable-python.mjs'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const PYTHON_RUNTIME_PACK_VERSION = 'v1'

/**
 * 解析命令行参数（支持 --scp ubuntu@ip:/var/www/html/mayi-updates）。
 */
function parseArgs(argv) {
  const out = {}
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i]
    if (token.startsWith('--')) {
      const key = token.slice(2)
      const val = argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[++i] : 'true'
      out[key] = val
    }
  }
  return out
}

/**
 * 构建“壳肉分离”架构下的独立 Python 运行时底座单文件归档包：
 * `release/python-runtime-<platform>-<arch>-v1.tar.gz`
 *
 * 仅需在首次部署服务器或修改 `runtime/requirements.txt` 依赖后构建上传一次；
 * 日常修改前端界面、`runtime/*.py`、`packages/doc_engine/*.py` 或 `skills/` 无需重新打包此底座！
 */
export function buildPythonRuntimePack() {
  buildPortablePython()

  const buildPythonDir = join(root, 'build-python')
  const releaseDir = join(root, 'release')
  mkdirSync(releaseDir, { recursive: true })

  const archiveName = `python-runtime-${process.platform}-${process.arch}-${PYTHON_RUNTIME_PACK_VERSION}.tar.gz`
  const archivePath = join(releaseDir, archiveName)
  rmSync(archivePath, { force: true })

  console.log(`[RuntimePack] 正在调用原生 tar 压缩生成独立 Python 底座单文件包: release/${archiveName} ...`)
  const tarBin = process.platform === 'win32' ? 'tar.exe' : 'tar'
  const res = spawnSync(tarBin, ['-czf', archivePath, '--exclude=.portable-stamp.json', '-C', buildPythonDir, '.'], {
    cwd: root,
    stdio: 'inherit'
  })
  if (res.status !== 0 || !existsSync(archivePath)) {
    throw new Error(`[RuntimePack] 生成 ${archiveName} 失败 (code=${res.status})`)
  }

  const sizeMb = Math.round((statSync(archivePath).size / 1024 / 1024) * 10) / 10
  console.log(`[RuntimePack] 独立 Python 底座包生成完毕: release/${archiveName} (${sizeMb} MB)`)
  return { archiveName, archivePath, sizeMb }
}

if (process.argv[1] && resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url))) {
  const args = parseArgs(process.argv.slice(2))
  const { archiveName, archivePath } = buildPythonRuntimePack()

  if (args.scp) {
    const target = args.scp.trim().replace(/\/+$/, '')
    console.log(`\n=== [上传独立 Python 底座包] scp release/${archiveName} -> ${target}/ ===`)
    const up = spawnSync('scp', [archivePath, `${target}/`], {
      cwd: root,
      stdio: 'inherit',
      shell: process.platform === 'win32'
    })
    if (up.status !== 0) {
      throw new Error(`上传 Python 底座包失败，退出码: ${up.status}`)
    }
    console.log(`\n✅ 独立 Python 底座包 ${archiveName} 已成功上传至 ${target}/ ！后续日常发版无需再传此包。`)
  }
}
