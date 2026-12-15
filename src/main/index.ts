import { app, BrowserWindow, dialog, ipcMain, shell } from 'electron'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { AppSettings, RendererEvent } from '../shared/protocol'
import { PythonRuntimeBootstrapService } from './python-bootstrap'
import { PythonRuntimeBridge } from './runtime-bridge'
import { LocalAppStore } from './store'
import { AppAutoUpdaterService } from './updater'
import { resolveSafeWorkspaceFile, validateSourceDirectory } from './workspace-guard'

const currentDir = dirname(fileURLToPath(import.meta.url))
let mainWindow: BrowserWindow | null = null

/**
 * 定位打包态与开发态下的项目根目录及 Python 运行时入口脚本。
 */
function resolveRuntimePaths(): { projectRoot: string; runtimeEntry: string } {
  if (app.isPackaged) {
    const resRoot = process.resourcesPath
    return {
      projectRoot: resRoot,
      runtimeEntry: join(resRoot, 'runtime', 'main.py')
    }
  }
  const devRoot = resolve(currentDir, '../..')
  return {
    projectRoot: devRoot,
    runtimeEntry: join(devRoot, 'runtime', 'main.py')
  }
}

/**
 * 向渲染层安全广播后端实时事件。
 */
function broadcast(event: RendererEvent): void {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('mayi:event', event)
  }
}

/**
 * 创建承载双栏智能体工作台的主窗口。
 */
function createMainWindow(): BrowserWindow {
  const preloadPath = join(currentDir, '../preload/index.cjs')
  const win = new BrowserWindow({
    width: 1460,
    height: 920,
    minWidth: 1120,
    minHeight: 700,
    title: '蚂蚁 Agent Plus - 通用智能体工作台',
    autoHideMenuBar: true,
    webPreferences: {
      preload: preloadPath,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false
    }
  })

  if (process.env.ELECTRON_RENDERER_URL) {
    void win.loadURL(process.env.ELECTRON_RENDERER_URL)
  } else {
    void win.loadFile(join(currentDir, '../renderer/index.html'))
  }
  return win
}

app.whenReady().then(() => {
  const dataRoot = app.isPackaged
    ? join(app.getPath('userData'), 'workspace-data')
    : join(resolve(currentDir, '../..'), '.mayi-plus-data')
  const { projectRoot, runtimeEntry } = resolveRuntimePaths()
  const store = new LocalAppStore(dataRoot)
  const bootstrap = new PythonRuntimeBootstrapService(store, broadcast, {
    isPackaged: app.isPackaged,
    projectRoot,
    resourcesPath: process.resourcesPath
  })
  const bridge = new PythonRuntimeBridge(projectRoot, runtimeEntry, store, broadcast, { bootstrap })
  const updater = new AppAutoUpdaterService(store, broadcast)

  ipcMain.handle('settings:get', () => store.getSettings())
  ipcMain.handle('settings:save', (_e, patch: Partial<AppSettings>) => {
    const prevUrl = store.getSettings().updateUrl
    const saved = store.saveSettings(patch)
    // 若用户修改了热更新服务器地址，立即异步触发一次新源连通性探测，并在引擎尚未就绪时自动重试拉取引擎
    if (saved.updateUrl && saved.updateUrl !== prevUrl) {
      void updater.checkForUpdates(true)
      if (bootstrap.getState().status === 'error') {
        bridge.prewarm()
      }
    }
    return saved
  })
  ipcMain.handle('runtime:getState', () => bootstrap.getState())
  ipcMain.handle('runtime:ensure', async () => {
    try {
      await bootstrap.ensureReady()
      bridge.prewarm()
    } catch {
      // 详细错误信息已包含在 bootstrap.getState() 中返回给前端
    }
    return bootstrap.getState()
  })
  ipcMain.handle('updater:getState', () => updater.getState())
  ipcMain.handle('updater:check', () => updater.checkForUpdates(false))
  ipcMain.handle('updater:quitAndInstall', async () => {
    // 热更新覆盖安装前先优雅停机并整树回收所有 Python/Word 子进程，防止句柄占用导致安装器替换失败。
    await bridge.shutdown(800)
    bridge.cancelAll()
    updater.quitAndInstall()
  })

  ipcMain.handle('session:list', () => store.listSessions())
  ipcMain.handle('session:create', (_e, input?: { title?: string; sourceDir?: string }) => {
    if (input?.sourceDir) {
      const check = validateSourceDirectory(input.sourceDir)
      if (!check.ok) throw new Error(check.reason)
      return store.createSession({ ...input, sourceDir: check.canonical })
    }
    return store.createSession(input)
  })
  ipcMain.handle('session:delete', (_e, sessionId: string) => {
    bridge.evictSession(sessionId)
    store.deleteSession(sessionId)
  })
  ipcMain.handle('session:setSourceDir', (_e, sessionId: string, sourceDir: string) => {
    const check = validateSourceDirectory(sourceDir)
    if (!check.ok || !check.canonical) throw new Error(check.reason || '无效目录')
    const updated = store.saveSession({ ...store.getSession(sessionId), sourceDir: check.canonical })
    broadcast({ type: 'session.updated', session: updated })
    return updated
  })
  ipcMain.handle('session:pickDirectory', async () => {
    if (!mainWindow) return null
    const res = await dialog.showOpenDialog(mainWindow, {
      title: '选择任务参考资料文件夹（只读挂载）',
      properties: ['openDirectory']
    })
    return res.canceled || res.filePaths.length === 0 ? null : res.filePaths[0]
  })

  ipcMain.handle('session:getMessages', (_e, sessionId: string) => store.getMessages(sessionId))
  ipcMain.handle('session:send', (_e, sessionId: string, prompt: string) => {
    void bridge.runTurn(sessionId, prompt)
  })
  ipcMain.handle('session:cancel', (_e, sessionId: string) => {
    bridge.cancel(sessionId)
  })
  ipcMain.handle('session:respondGate', (_e, sessionId: string, gateId: string, approved: boolean, feedback?: string) => {
    bridge.respondToGate(sessionId, gateId, approved, feedback)
  })

  ipcMain.handle('workspace:listFiles', (_e, sessionId: string) => store.scanWorkspaceFiles(sessionId))
  ipcMain.handle('workspace:readFile', (_e, sessionId: string, relPath: string) => {
    const session = store.getSession(sessionId)
    const full = resolveSafeWorkspaceFile(session.workspaceDir, relPath)
    if (!existsSync(full)) throw new Error(`文件不存在: ${relPath}`)
    return readFileSync(full, 'utf8')
  })
  ipcMain.handle('workspace:saveFile', (_e, sessionId: string, relPath: string, content: string) => {
    const session = store.getSession(sessionId)
    const full = resolveSafeWorkspaceFile(session.workspaceDir, relPath)
    mkdirSync(dirname(full), { recursive: true })
    writeFileSync(full, content, 'utf8')
    broadcast({
      type: 'workspace.files',
      sessionId,
      files: store.scanWorkspaceFiles(sessionId),
      changedPath: relPath
    })
  })
  ipcMain.handle('workspace:openPath', async (_e, sessionId: string, relPath: string) => {
    const session = store.getSession(sessionId)
    const full = resolveSafeWorkspaceFile(session.workspaceDir, relPath)
    if (existsSync(full)) {
      await shell.openPath(full)
    }
  })
  ipcMain.handle('workspace:revealPath', async (_e, sessionId: string, relPath: string) => {
    const session = store.getSession(sessionId)
    const full = resolveSafeWorkspaceFile(session.workspaceDir, relPath)
    // 调用系统资源管理器直接打开父目录并高亮选中该目标文件，方便用户复制、发送或上传投标系统。
    if (existsSync(full)) {
      shell.showItemInFolder(full)
    } else if (existsSync(dirname(full))) {
      await shell.openPath(dirname(full))
    }
  })

  mainWindow = createMainWindow()
  // 主窗口创建后立即后台静默预热常驻 Python 守护进程，消除用户首轮对话冷启动等待。
  bridge.prewarm()
  updater.start()

  // 主应用退出前强制清理全部会话派生的后台进程树，杜绝孤儿进程驻留内存或锁死工作区文档。
  app.on('before-quit', () => {
    bridge.cancelAll()
  })

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) mainWindow = createMainWindow()
  })
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit()
})
