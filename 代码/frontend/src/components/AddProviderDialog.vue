<script setup lang="ts">
/** 添加服务商：从预设里挑一家（或 OpenAI 兼容自建），地址可以当场改，创建后再填 Key。 */
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import AppIcon from '@/components/AppIcon.vue'
import { ttsEngineOf } from '@/lib/voices'
import { useProviderStore } from '@/stores/providers'

const store = useProviderStore()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ created: [id: string] }>()

const picked = ref('dashscope')
/** 接口地址：选了哪个预设就带出它的地址，可以改（代理、别的地域、自建网关）；自定义的要自己填 */
const baseUrl = ref('')

watch(
  [picked, open],
  () => {
    baseUrl.value = store.presets.find((p) => p.id === picked.value)?.baseUrl ?? ''
  },
  { immediate: true },
)

function confirm() {
  const url = baseUrl.value.trim()
  if (!url) {
    ElMessage.warning('请填写 Base URL')
    return
  }
  const id = store.addProvider(picked.value, url)
  open.value = false
  emit('created', id)
}
</script>

<template>
  <el-dialog v-model="open" width="540px" align-center>
    <template #header>
      <div class="head">
        <span class="ico"><AppIcon name="plug" :size="16" /></span>
        <div class="head-txt">
          <h3>添加服务商</h3>
          <p class="head-sub">选择预设模板或自定义 OpenAI 兼容接口，添加后再配置密钥</p>
        </div>
      </div>
    </template>

    <div class="presets">
      <label v-for="p in store.presets" :key="p.id" class="preset" :class="{ on: picked === p.id }">
        <el-radio v-model="picked" :value="p.id" />
        <span class="p-main">
          <span class="p-head">
            <b>{{ p.name }}</b>
            <span v-if="ttsEngineOf(p.baseUrl, p.ttsModels?.[0])" class="chip chip--ok">支持语音</span>
          </span>
          <em class="mono p-url" :title="p.baseUrl || '自定义地址'">{{ p.baseUrl || '自定义地址' }}</em>
          <em v-if="p.note" class="p-note">{{ p.note }}</em>
          <span class="models">
            <span v-for="m in p.textModels.slice(0, 2)" :key="m" class="chip">文本 · {{ m }}</span>
            <span v-for="m in p.visionModels.slice(0, 1)" :key="m" class="chip chip--accent">视觉 · {{ m }}</span>
            <span v-if="!p.textModels.length" class="chip chip--outline">自定义模型名称</span>
          </span>
        </span>
      </label>
    </div>

    <div class="url-row">
      <label for="add-provider-url">Base URL</label>
      <el-input id="add-provider-url" v-model="baseUrl" class="mono-input" placeholder="https://…/v1" @keyup.enter="confirm" />
    </div>

    <template #footer>
      <el-button @click="open = false">取消</el-button>
      <el-button type="primary" @click="confirm">添加</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.ico {
  width: 36px;
  height: 36px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  border-radius: var(--r-btn);
  border: 1px solid color-mix(in srgb, var(--accent) 22%, transparent);
  background: var(--accent-weak);
  color: var(--accent);
}

.head-txt {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

h3 {
  font-size: var(--fs-lg);
  color: var(--text-1);
}

.head-sub {
  margin: 0;
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 400;
}

.url-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: var(--sp-3);
  padding: 0 3px;
}

.url-row label {
  flex: 0 0 auto;
  color: var(--text-2);
  font-size: var(--fs-sm);
}

.url-row .mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-sm);
}

.presets {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  max-height: 44vh;
  overflow: auto;
  padding: 3px;
}

.preset {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  padding: 13px 15px;
  border: 1px solid var(--border);
  border-radius: var(--r-card);
  background: var(--bg-elevated);
  cursor: pointer;
  transition:
    border-color var(--dur-fast),
    background-color var(--dur-fast),
    box-shadow var(--dur-fast);
}

.preset:hover {
  border-color: var(--border-strong);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
}

.preset.on {
  border-color: var(--accent-fill);
  background: var(--accent-weak);
  box-shadow: 0 0 0 2px var(--focus-ring);
}

.preset :deep(.el-radio) {
  --el-color-primary: var(--accent-fill);
  height: 22px;
  margin-right: 0;
}

.preset :deep(.el-radio__label) {
  display: none;
}

.p-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1;
  min-width: 0;
}

.p-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.p-head b {
  font-size: var(--fs-md);
  color: var(--text-1);
}

.p-url {
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-style: normal;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.p-note {
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-style: normal;
  line-height: 1.45;
  white-space: normal;
}

.models {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 4px;
}
</style>
