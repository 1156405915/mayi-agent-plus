<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import type { AppSettings, AppUpdateState } from '@shared/protocol'

const props = defineProps<{
  visible: boolean
  settings: AppSettings
  updateState: AppUpdateState
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'save', patch: AppSettings): void
  (e: 'checkUpdate'): void
  (e: 'installUpdate'): void
}>()

const showVisionConfig = ref(false)

const form = reactive<AppSettings>({
  apiKey: '',
  baseUrl: 'https://api.deepseek.com',
  model: 'deepseek-chat',
  reasoningModel: 'deepseek-reasoner',
  visionBaseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  visionApiKey: '',
  visionModel: 'qwen3-vl-plus',
  autoApproveGates: false,
  updateUrl: ''
})

watch(
  () => props.visible,
  (open) => {
    if (open) {
      Object.assign(form, props.settings)
      form.reasoningModel = props.settings.reasoningModel ?? ''
      form.visionBaseUrl = props.settings.visionBaseUrl || 'https://dashscope.aliyuncs.com/compatible-mode/v1'
      form.visionApiKey = props.settings.visionApiKey || ''
      form.visionModel = props.settings.visionModel || 'qwen3-vl-plus'
      form.updateUrl = props.settings.updateUrl || ''
      if (form.visionApiKey) {
        showVisionConfig.value = true
      }
    }
  },
  { immediate: true }
)

/**
 * 提交并持久化主快写模型、深度推理质检模型、多模态识图模型与门禁热更新配置。
 */
function handleSave(): void {
  emit('save', {
    apiKey: form.apiKey.trim(),
    baseUrl: form.baseUrl.trim() || 'https://api.deepseek.com',
    model: form.model.trim() || 'deepseek-chat',
    reasoningModel: (form.reasoningModel || '').trim(),
    visionBaseUrl: (form.visionBaseUrl || '').trim() || 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    visionApiKey: (form.visionApiKey || '').trim(),
    visionModel: (form.visionModel || '').trim() || 'qwen3-vl-plus',
    autoApproveGates: form.autoApproveGates,
    updateUrl: (form.updateUrl || '').trim()
  })
}
</script>

<template>
  <div v-if="visible" class="modal-mask" @click.self="emit('close')">
    <div class="modal-card" style="max-height: 88vh; overflow-y: auto">
      <h3 style="margin: 0 0 14px; font-size: 16px">多模型分工路由、执行策略与热更新设置</h3>

      <div class="form-field">
        <label>主力文本 API Base URL（兼容 OpenAI / DeepSeek 接口）</label>
        <input v-model="form.baseUrl" type="text" placeholder="https://api.deepseek.com" />
      </div>

      <div class="form-field">
        <label>主力文本 API Key（同时驱动快写模型与同账号推理模型）</label>
        <input v-model="form.apiKey" type="password" placeholder="sk-..." />
      </div>

      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px">
        <div class="form-field">
          <label>高速并发撰稿模型 (Fast Model)</label>
          <input v-model="form.model" type="text" placeholder="deepseek-chat / deepseek-flash" />
        </div>

        <div class="form-field">
          <label>青天严审推理模型 (Reasoning Model)</label>
          <input
            v-model="form.reasoningModel"
            type="text"
            placeholder="deepseek-reasoner（留空复用左栏）"
          />
        </div>
      </div>

      <div
        style="
          border: 1px solid var(--border);
          border-radius: 6px;
          padding: 8px 10px;
          margin-bottom: 12px;
          background: var(--bg-soft, #f8fafc);
        "
      >
        <div
          style="display: flex; justify-content: space-between; align-items: center; cursor: pointer; font-size: 12.5px"
          @click="showVisionConfig = !showVisionConfig"
        >
          <span>
            <strong>多模态蓝图与扫描件识图模型</strong>
            <span style="color: var(--text-muted); margin-left: 6px">
              （推荐：{{ form.visionModel || 'qwen3-vl-plus' }}）
            </span>
          </span>
          <span style="color: #2563eb">{{ showVisionConfig ? '收起 ▲' : '展开配置 ▼' }}</span>
        </div>

        <div v-if="showVisionConfig" style="margin-top: 10px">
          <div class="form-field">
            <label>视觉接口 Base URL（如阿里云百炼 DashScope 兼容网关）</label>
            <input
              v-model="form.visionBaseUrl"
              type="text"
              placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1"
            />
          </div>
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px">
            <div class="form-field" style="margin-bottom: 4px">
              <label>视觉模型 API Key（可选独立凭证）</label>
              <input v-model="form.visionApiKey" type="password" placeholder="sk-...（留空时仅用本地OCR兜底）" />
            </div>
            <div class="form-field" style="margin-bottom: 4px">
              <label>视觉模型名称 (Vision Model)</label>
              <input v-model="form.visionModel" type="text" placeholder="qwen3-vl-plus" />
            </div>
          </div>
        </div>
      </div>

      <div class="form-field" style="display: flex; align-items: center; gap: 8px">
        <input id="autoGate" v-model="form.autoApproveGates" type="checkbox" />
        <label for="autoGate" style="margin: 0; font-weight: 400">
          全自动放行规划门禁（关闭时复杂任务会在产出目录大纲后暂停供确认）
        </label>
      </div>

      <hr style="border: none; border-top: 1px solid var(--border); margin: 12px 0" />

      <div class="form-field">
        <label>自动更新服务器地址（留空则使用安装包内置服务器地址）</label>
        <input
          v-model="form.updateUrl"
          type="text"
          placeholder="例如：https://updates.your-domain.com/mayi-plus/"
        />
      </div>

      <div
        style="
          display: flex;
          justify-content: space-between;
          align-items: center;
          font-size: 12px;
          color: var(--text-muted);
          background: var(--bg-soft, #f6f8fa);
          padding: 8px 10px;
          border-radius: 6px;
        "
      >
        <div>
          当前版本：<strong>v{{ updateState.currentVersion }}</strong>
          <span v-if="updateState.status === 'checking'" style="margin-left: 8px">正在连接服务器检查...</span>
          <span v-else-if="updateState.status === 'not-available'" style="margin-left: 8px; color: #16a34a">
            已是最新版本
          </span>
          <span v-else-if="updateState.status === 'downloading'" style="margin-left: 8px; color: #2563eb">
            正在后台增量下载 v{{ updateState.latestVersion }} ({{ updateState.percent ?? 0 }}%)
          </span>
          <span v-else-if="updateState.status === 'downloaded'" style="margin-left: 8px; color: #16a34a">
            新版本 v{{ updateState.latestVersion }} 已下载完毕
          </span>
          <span v-else-if="updateState.errorMessage" style="margin-left: 8px; color: #dc2626">
            {{ updateState.errorMessage }}
          </span>
        </div>
        <button
          v-if="updateState.status === 'downloaded'"
          type="button"
          class="btn btn-primary"
          style="padding: 4px 10px; font-size: 12px"
          @click="emit('installUpdate')"
        >
          立即重启升级
        </button>
        <button
          v-else
          type="button"
          class="btn"
          style="padding: 4px 10px; font-size: 12px"
          :disabled="updateState.status === 'checking' || updateState.status === 'downloading'"
          @click="emit('checkUpdate')"
        >
          检查更新
        </button>
      </div>

      <div style="display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px">
        <button class="btn" @click="emit('close')">取消</button>
        <button class="btn btn-primary" @click="handleSave">保存设置</button>
      </div>
    </div>
  </div>
</template>
