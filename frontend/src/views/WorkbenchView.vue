<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="actionPrompt.visible" class="modal-backdrop" data-testid="action-modal">
      <form class="modal" @submit.prevent="confirmPromptedAction">
        <h3>{{ actionPrompt.action }} · {{ actionPrompt.rowLabel }}</h3>
        <label class="create-field">
          <span>{{ actionPrompt.fieldLabel }}</span>
          <input
            v-model="actionPrompt.value"
            :data-testid="actionPrompt.fieldKey"
            :placeholder="actionPrompt.placeholder"
            required
          />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="closeActionPrompt">取消</button>
          <button class="btn primary" data-testid="submit-action" type="submit" :disabled="acting">
            {{ acting ? '提交中…' : '确认执行' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="receiptNotice" class="receipt-banner" :class="receiptNotice.ok ? 'ok' : 'warn'" data-testid="receipt-notice">
      <strong>封孔交接回执 {{ receiptNotice.receipt.id }}</strong>
      <span>状态：{{ receiptNotice.receipt['回执状态'] }}{{ receiptNotice.receipt['待补'] ? '（待补）' : '' }}</span>
      <span>末轮证据日志：{{ receiptNotice.receipt['末轮证据日志'] }}（第{{ receiptNotice.receipt['证据版本'] }}版）</span>
      <span>接班可执行动作：{{ receiptNotice.receipt['接班可执行动作'].join('、') }}</span>
      <button class="link" type="button" @click="receiptNotice = null">关闭</button>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import type { ActionResult, EntryRow, SealingReceipt } from '@/data/types'

// 这些动作执行前需要补充参数，先弹窗收集再提交
const ACTION_PROMPTS: Record<string, { fieldKey: string; fieldLabel: string; placeholder: string }> = {
  申请封孔: {
    fieldKey: '末轮日志id',
    fieldLabel: '末轮日志id（可留空，默认取该孔当前末轮日志）',
    placeholder: '例如 6，留空则自动匹配',
  },
  末轮更正: {
    fieldKey: '更正资料',
    fieldLabel: '更正资料',
    placeholder: '请填写末轮更正内容与依据',
  },
}

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const acting = ref(false)
const createValues = ref<Record<string, string>>({})
const receiptNotice = ref<(ActionResult & { receipt: SealingReceipt }) | null>(null)
const actionPrompt = ref<{
  visible: boolean
  action: string
  row: EntryRow | null
  rowLabel: string
  fieldKey: string
  fieldLabel: string
  placeholder: string
  value: string
}>({
  visible: false,
  action: '',
  row: null,
  rowLabel: '',
  fieldKey: '',
  fieldLabel: '',
  placeholder: '',
  value: '',
})
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  const prompt = ACTION_PROMPTS[action]
  if (prompt) {
    actionPrompt.value = {
      visible: true,
      action,
      row,
      rowLabel: String(row[meta.fields[0]] ?? row.id),
      fieldKey: prompt.fieldKey,
      fieldLabel: prompt.fieldLabel,
      placeholder: prompt.placeholder,
      value: '',
    }
    return
  }
  await dispatchAction(action, row, {})
}

function closeActionPrompt() {
  actionPrompt.value.visible = false
  actionPrompt.value.row = null
  actionPrompt.value.value = ''
}

async function confirmPromptedAction() {
  const { action, row, fieldKey, value } = actionPrompt.value
  if (!row) return
  // 申请封孔允许留空（后端自动匹配末轮日志）；末轮更正必填更正资料
  if (action === '末轮更正' && !value.trim()) {
    errorMessage.value = '末轮更正必须附更正资料'
    return
  }
  const values: Record<string, string> = {}
  if (value.trim()) values[fieldKey] = value.trim()
  closeActionPrompt()
  await dispatchAction(action, row, values)
}

async function dispatchAction(
  action: string,
  row: EntryRow,
  values: Record<string, string>,
) {
  acting.value = true
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action, values)
    if (!result.ok) throw new Error(result.message)
    if (result.receipt) {
      receiptNotice.value = result as ActionResult & { receipt: SealingReceipt }
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    acting.value = false
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
