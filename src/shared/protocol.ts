/**
 * 前后端共享纯通用协议定义（零行业字段耦合）。
 */

export type SessionStatus = 'idle' | 'running' | 'waiting_gate' | 'error'

export type StepStatus = 'pending' | 'in_progress' | 'done' | 'skipped'

export interface AppSettings {
  apiKey: string
  baseUrl: string
  model: string
  /**
   * 深度推理与严苛质检模型（如 deepseek-reasoner）；
   * 复用主 baseUrl 与 apiKey，专供 inspector / reviewer 子代理慢思考挑刺，留空时自动回退使用 model。
   */
  reasoningModel?: string
  /**
   * 独立多模态视觉识图模型配置组（专攻扫描件与 @A3.pdf 施工蓝图，推荐阿里云百炼 qwen3-vl-plus）。
   */
  visionBaseUrl?: string
  visionApiKey?: string
  visionModel?: string
  autoApproveGates: boolean
  /**
   * 可选的自有服务器热更新源地址（如 https://updates.your-domain.com/mayi-plus/）；
   * 留空时默认使用安装包内置的 publish.url。
   */
  updateUrl?: string
}

export type UpdateStatusKind =
  | 'idle'
  | 'checking'
  | 'available'
  | 'not-available'
  | 'downloading'
  | 'downloaded'
  | 'error'

export interface AppUpdateState {
  status: UpdateStatusKind
  currentVersion: string
  latestVersion?: string
  percent?: number
  transferredBytes?: number
  totalBytes?: number
  bytesPerSecond?: number
  releaseNotes?: string
  errorMessage?: string
  checkedAt?: number
}

export type PythonRuntimeStatusKind = 'checking' | 'downloading' | 'extracting' | 'ready' | 'error'

export interface PythonRuntimeState {
  status: PythonRuntimeStatusKind
  runtimeVersion: string
  percent?: number
  transferredMb?: number
  totalMb?: number
  speedMbPerSec?: number
  pythonPath?: string
  sourceUrl?: string
  errorMessage?: string
}

export interface CognitiveStep {
  id: string
  title: string
  status: StepStatus
  detail: string
}

export interface ToolExecutionRecord {
  id: string
  toolName: string
  status: 'running' | 'succeeded' | 'failed'
  input: string
  output?: string
  durationMs?: number
}

export interface GatePrompt {
  id: string
  kind: string
  title: string
  summary: string
  reviewFiles: string[]
  resolved?: boolean
  approved?: boolean
  feedback?: string
}

export interface WorkspaceFileItem {
  path: string
  fullPath?: string
  name: string
  ext: string
  bytes: number
  updatedAt: number
  isDeliverable: boolean
}

export interface ChatMessage {
  id: string
  sessionId: string
  role: 'user' | 'assistant'
  text: string
  tools: ToolExecutionRecord[]
  gate?: GatePrompt
  isError?: boolean
  createdAt: number
}

export interface SessionRecord {
  id: string
  title: string
  status: SessionStatus
  workspaceDir: string
  sourceDir: string
  steps: CognitiveStep[]
  createdAt: number
  updatedAt: number
}

export type RendererEvent =
  | { type: 'session.updated'; session: SessionRecord }
  | { type: 'message.updated'; sessionId: string; message: ChatMessage }
  | { type: 'workspace.files'; sessionId: string; files: WorkspaceFileItem[]; changedPath?: string }
  | { type: 'subagent.status'; sessionId: string; id: string; title: string; status: string }
  | { type: 'activity.status'; sessionId: string; label: string }
  | { type: 'updater.status'; state: AppUpdateState }
  | { type: 'runtime.status'; state: PythonRuntimeState }

export interface MayiDesktopApi {
  getSettings(): Promise<AppSettings>
  saveSettings(patch: Partial<AppSettings>): Promise<AppSettings>
  getRuntimeState(): Promise<PythonRuntimeState>
  ensurePythonRuntime(): Promise<PythonRuntimeState>
  getUpdateState(): Promise<AppUpdateState>
  checkForUpdates(): Promise<AppUpdateState>
  quitAndInstallUpdate(): Promise<void>
  listSessions(): Promise<SessionRecord[]>
  createSession(input?: { title?: string; sourceDir?: string }): Promise<SessionRecord>
  deleteSession(sessionId: string): Promise<void>
  setSourceDir(sessionId: string, sourceDir: string): Promise<SessionRecord>
  pickDirectory(): Promise<string | null>
  getMessages(sessionId: string): Promise<ChatMessage[]>
  sendMessage(sessionId: string, prompt: string): Promise<void>
  cancelSession(sessionId: string): Promise<void>
  respondGate(sessionId: string, gateId: string, approved: boolean, feedback?: string): Promise<void>
  listWorkspaceFiles(sessionId: string): Promise<WorkspaceFileItem[]>
  readWorkspaceFile(sessionId: string, relPath: string): Promise<string>
  saveWorkspaceFile(sessionId: string, relPath: string, content: string): Promise<void>
  openWorkspacePath(sessionId: string, relPath: string): Promise<void>
  revealWorkspacePath(sessionId: string, relPath: string): Promise<void>
  onEvent(listener: (event: RendererEvent) => void): () => void
}
