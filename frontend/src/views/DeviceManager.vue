<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../api'
import { formatDateTime } from '../utils/format'

const message = ElMessage
const loading = ref(false)
const keys = ref([])
const devices = ref([])

// 新建密钥弹窗
const createModal = ref(false)
const createForm = ref({ name: '', description: '' })

// 明文密钥弹窗（仅创建/重置后显示一次）
const secretModal = ref(false)
const secret = ref({ name: '', key: '' })

// 设备录音弹窗
const recModal = ref(false)
const recLoading = ref(false)
const recDevice = ref(null)
const recordings = ref([])

// 设备文件弹窗
const fileModal = ref(false)
const fileLoading = ref(false)
const fileDevice = ref(null)
const files = ref([])
const showMissing = ref(false)

const fileSummary = computed(() => {
  const uploaded = files.value.filter((f) => f.upload_status === 'completed')
  return {
    total: files.value.length,
    size: files.value.reduce((sum, f) => sum + (f.size || 0), 0),
    uploaded: uploaded.length,
    uploadedSize: uploaded.reduce((sum, f) => sum + (f.size || 0), 0),
  }
})

const baseUrl = computed(() => `${window.location.origin}/api/device`)

const STATUS_LABELS = {
  uploaded: '已上传',
  transcribing: '转录中',
  transcribed: '转录完成',
  summarizing: '总结中',
  summarized: '总结完成',
  error: '失败',
}

const STATUS_TYPES = {
  uploaded: 'info',
  transcribing: 'warning',
  transcribed: 'primary',
  summarizing: 'warning',
  summarized: 'success',
  error: 'danger',
}

function statusLabel(status) {
  return STATUS_LABELS[status] || status
}

function statusType(status) {
  return STATUS_TYPES[status] || 'info'
}

function formatBytes(bytes) {
  if (bytes === null || bytes === undefined) return '-'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let i = 0
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024
    i++
  }
  return `${value.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}

function formatSkew(ms) {
  if (ms === null || ms === undefined) return '-'
  if (Math.abs(ms) < 1000) return '正常'
  const sec = Math.round(ms / 1000)
  return sec > 0 ? `慢 ${sec} 秒` : `快 ${Math.abs(sec)} 秒`
}

function batteryColor(percent) {
  if (percent === null || percent === undefined) return '#909399'
  if (percent <= 15) return '#f56c6c'
  if (percent <= 40) return '#e6a23c'
  return '#67c23a'
}

function formatDuration(sec) {
  if (sec === null || sec === undefined) return '-'
  const s = Math.round(sec)
  const m = Math.floor(s / 60)
  return m ? `${m}分${String(s % 60).padStart(2, '0')}秒` : `${s}秒`
}

function uploadLabel(file) {
  if (file.upload_status === 'completed') return file.recording_id ? '已上传' : '已上传（系统录音已删除）'
  if (file.upload_status === 'uploading') {
    const pct = file.size ? Math.min(100, Math.round((file.uploaded_bytes / file.size) * 100)) : 0
    return `上传中 ${pct}%`
  }
  return file.device_uploaded ? '设备标记已传，系统无记录' : '未上传'
}

function uploadType(file) {
  if (file.upload_status === 'completed') return file.recording_id ? 'success' : 'danger'
  if (file.upload_status === 'uploading') return 'warning'
  return file.device_uploaded ? 'danger' : 'info'
}

function deleteLabel(file) {
  if (file.deleted_at) return '已删除'
  if (file.delete_requested_at) return '待设备执行'
  if (file.delete_error) return `失败：${file.delete_error}`
  return file.present ? '-' : '已不在设备上'
}

function deleteType(file) {
  if (file.deleted_at) return 'success'
  if (file.delete_requested_at) return 'warning'
  if (file.delete_error) return 'danger'
  return 'info'
}

function canDelete(file) {
  return (
    file.present &&
    !file.deleted_at &&
    !file.delete_requested_at &&
    file.upload_status === 'completed' &&
    !!file.recording_id
  )
}

async function load() {
  loading.value = true
  try {
    const [k, d] = await Promise.all([api.deviceKeys(), api.devices()])
    keys.value = k
    devices.value = d
  } catch (e) {
    message.error(e._msg || '加载失败')
  } finally {
    loading.value = false
  }
}

function openCreate() {
  createForm.value = { name: '', description: '' }
  createModal.value = true
}

async function confirmCreate() {
  if (!createForm.value.name.trim()) {
    message.warning('请输入密钥名称')
    return
  }
  try {
    const created = await api.createDeviceKey(createForm.value)
    createModal.value = false
    secret.value = { name: created.name, key: created.key }
    secretModal.value = true
    await load()
  } catch (e) {
    message.error(e._msg || '创建失败')
  }
}

async function toggleKey(key) {
  try {
    await api.updateDeviceKey(key.id, { is_enabled: !key.is_enabled })
    message.success(key.is_enabled ? '已停用' : '已启用')
    await load()
  } catch (e) {
    message.error(e._msg || '操作失败')
  }
}

async function regenerateKey(key) {
  try {
    await ElMessageBox.confirm('重置后旧密钥立即失效，设备需要重新配置。确认重置？', '重置密钥', { type: 'warning' })
    const updated = await api.regenerateDeviceKey(key.id)
    secret.value = { name: updated.name, key: updated.key }
    secretModal.value = true
    await load()
  } catch (e) {
    if (e !== 'cancel') message.error(e._msg || '重置失败')
  }
}

async function deleteKey(key) {
  try {
    await ElMessageBox.confirm(`确认删除密钥「${key.name}」？使用它的设备将无法再接入。`, '删除', { type: 'warning' })
    await api.deleteDeviceKey(key.id)
    message.success('已删除')
    await load()
  } catch (e) {
    if (e !== 'cancel') message.error(e._msg || '删除失败')
  }
}

async function renameDevice(device) {
  try {
    const { value } = await ElMessageBox.prompt('设备备注名称', '重命名', { inputValue: device.name || '' })
    await api.updateDevice(device.sn, { name: value })
    message.success('已保存')
    await load()
  } catch (e) {
    if (e !== 'cancel') message.error(e._msg || '保存失败')
  }
}

async function deleteDevice(device) {
  try {
    await ElMessageBox.confirm(`确认删除设备「${device.sn}」的记录？已上传的录音不受影响。`, '删除', { type: 'warning' })
    await api.deleteDevice(device.sn)
    message.success('已删除')
    await load()
  } catch (e) {
    if (e !== 'cancel') message.error(e._msg || '删除失败')
  }
}

async function openRecordings(device) {
  recDevice.value = device
  recordings.value = []
  recModal.value = true
  recLoading.value = true
  try {
    recordings.value = await api.deviceRecordings(device.sn)
  } catch (e) {
    message.error(e._msg || '加载失败')
  } finally {
    recLoading.value = false
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
    message.success('已复制')
  } catch {
    message.warning('复制失败，请手动选择复制')
  }
}

async function loadFiles() {
  if (!fileDevice.value) return
  fileLoading.value = true
  try {
    files.value = await api.deviceFiles(fileDevice.value.sn, showMissing.value)
  } catch (e) {
    message.error(e._msg || '加载失败')
  } finally {
    fileLoading.value = false
  }
}

async function openFiles(device) {
  fileDevice.value = device
  files.value = []
  showMissing.value = false
  fileModal.value = true
  await loadFiles()
}

async function deleteFile(file) {
  try {
    await ElMessageBox.confirm(
      `确认在录音笔上删除「${file.filename}」？录音笔下次在线时执行，系统里已上传的录音不受影响。`,
      '删除设备文件',
      { type: 'warning' }
    )
    const res = await api.requestDeviceFileDelete(fileDevice.value.sn, [file.client_key])
    const skipped = Object.values(res.skipped || {})
    if (skipped.length) message.warning(skipped[0])
    else message.success('已下发删除指令，录音笔下次在线时执行')
    await loadFiles()
  } catch (e) {
    if (e !== 'cancel') message.error(e._msg || '操作失败')
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <div class="page-header">
      <span class="page-title">🔌 设备接入</span>
      <el-button @click="load">刷新</el-button>
    </div>

    <el-alert type="info" :closable="false" style="margin-bottom: 18px">
      <template #title>外部设备接入方式</template>
      <div class="hint">
        <div>接口地址：<code>{{ baseUrl }}</code></div>
        <div>认证方式：请求头 <code>X-API-Key: &lt;密钥&gt;</code></div>
        <div>可用接口：<code>GET /time</code> 校时 · <code>POST /heartbeat</code> 上报电量与充电状态（响应里带待执行的删除指令 <code>deletes</code>）· <code>POST /uploads/init</code> + <code>PATCH /uploads/{id}</code> + <code>POST /uploads/{id}/complete</code> 分片断点续传 · <code>POST /files</code> 上报本地文件清单 · <code>POST /files/deleted</code> 回报删除结果 · <code>GET /recordings?sn=</code> 查询录音状态</div>
      </div>
    </el-alert>

    <!-- 设备密钥 -->
    <el-card shadow="never" style="margin-bottom: 18px">
      <template #header>
        <div class="card-header">
          <span>🔑 设备密钥</span>
          <el-button type="primary" size="small" @click="openCreate">＋ 新建密钥</el-button>
        </div>
      </template>
      <el-empty v-if="!keys.length" description="还没有密钥，新建一个并配置给设备" :image-size="80" />
      <el-table v-else :data="keys" size="small" stripe>
        <el-table-column prop="name" label="名称" min-width="140" />
        <el-table-column prop="key_prefix" label="密钥前缀" width="140">
          <template #default="{ row }"><code>{{ row.key_prefix }}…</code></template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.is_enabled ? 'success' : 'danger'" size="small">
              {{ row.is_enabled ? '启用' : '停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="最近使用" width="160">
          <template #default="{ row }">{{ formatDateTime(row.last_used_at) }}</template>
        </el-table-column>
        <el-table-column label="创建时间" width="160">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="description" label="备注" min-width="140" />
        <el-table-column label="操作" width="200" fixed="right">
          <template #default="{ row }">
            <el-button size="small" text @click="toggleKey(row)">{{ row.is_enabled ? '停用' : '启用' }}</el-button>
            <el-button size="small" text type="warning" @click="regenerateKey(row)">重置</el-button>
            <el-button size="small" text type="danger" @click="deleteKey(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 设备列表 -->
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>📟 已接入设备</span>
        </div>
      </template>
      <el-empty v-if="!devices.length" description="还没有设备上报心跳" :image-size="80" />
      <el-row v-else :gutter="16">
        <el-col v-for="d in devices" :key="d.sn" :span="12" :xs="24" :sm="12" :md="12">
          <el-card shadow="hover" style="margin-bottom: 16px">
            <template #header>
              <div class="card-header">
                <div class="card-header-left">
                  <span>{{ d.name || d.sn }}</span>
                  <el-tag :type="d.online ? 'success' : 'info'" size="small">{{ d.online ? '在线' : '离线' }}</el-tag>
                </div>
                <div class="card-header-right">
                  <el-button size="small" text @click="openFiles(d)">设备文件</el-button>
                  <el-button size="small" text @click="openRecordings(d)">录音状态</el-button>
                  <el-button size="small" text @click="renameDevice(d)">✏️</el-button>
                  <el-button size="small" text type="danger" @click="deleteDevice(d)">🗑</el-button>
                </div>
              </div>
            </template>
            <el-descriptions :column="2" size="small" border>
              <el-descriptions-item label="序列号">{{ d.sn }}</el-descriptions-item>
              <el-descriptions-item label="电量">
                <el-progress
                  v-if="d.battery !== null && d.battery !== undefined"
                  :percentage="d.battery"
                  :color="batteryColor(d.battery)"
                  :stroke-width="10"
                />
                <span v-else>-</span>
              </el-descriptions-item>
              <el-descriptions-item label="充电">
                <el-tag :type="d.charging ? 'success' : 'info'" size="small">{{ d.charging ? '充电中' : '未充电' }}</el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="剩余存储">{{ formatBytes(d.free_bytes) }}</el-descriptions-item>
              <el-descriptions-item label="WiFi">{{ d.ssid || '-' }}</el-descriptions-item>
              <el-descriptions-item label="固件">{{ d.firmware || '-' }}</el-descriptions-item>
              <el-descriptions-item label="客户端">{{ d.client_version || '-' }}</el-descriptions-item>
              <el-descriptions-item label="时钟偏差">{{ formatSkew(d.clock_skew_ms) }}</el-descriptions-item>
              <el-descriptions-item label="IP">{{ d.ip_address || '-' }}</el-descriptions-item>
              <el-descriptions-item label="最近上报">{{ formatDateTime(d.last_seen_at) }}</el-descriptions-item>
            </el-descriptions>
          </el-card>
        </el-col>
      </el-row>
    </el-card>

    <!-- 新建密钥 -->
    <el-dialog v-model="createModal" title="新建设备密钥" width="460px">
      <el-form label-position="top">
        <el-form-item label="名称" required>
          <el-input v-model="createForm.name" placeholder="如：录音笔 E1、会议室平板" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="createForm.description" placeholder="可选" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createModal = false">取消</el-button>
        <el-button type="primary" @click="confirmCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- 明文密钥（仅显示一次） -->
    <el-dialog v-model="secretModal" title="请复制并保存密钥" width="560px">
      <el-alert type="warning" :closable="false" title="密钥明文只显示这一次，关闭后无法再次查看" style="margin-bottom: 12px" />
      <div class="secret-name">{{ secret.name }}</div>
      <div class="secret-box">
        <code>{{ secret.key }}</code>
        <el-button size="small" text type="primary" @click="copyText(secret.key)">复制</el-button>
      </div>
      <template #footer>
        <el-button type="primary" @click="secretModal = false">我已保存</el-button>
      </template>
    </el-dialog>

    <!-- 设备录音状态 -->
    <el-dialog v-model="recModal" :title="`录音状态 · ${recDevice?.name || recDevice?.sn || ''}`" width="860px">
      <el-table v-loading="recLoading" :data="recordings" size="small" stripe>
        <el-table-column prop="title" label="标题" min-width="180" show-overflow-tooltip />
        <el-table-column prop="filename" label="文件名" min-width="160" show-overflow-tooltip />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="录音时间" width="160">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="error_message" label="错误信息" min-width="160" show-overflow-tooltip />
      </el-table>
      <el-empty v-if="!recLoading && !recordings.length" description="该设备还没有上传过录音" :image-size="80" />
    </el-dialog>

    <!-- 设备本地文件 -->
    <el-dialog v-model="fileModal" :title="`设备文件 · ${fileDevice?.name || fileDevice?.sn || ''}`" width="1040px">
      <div class="file-toolbar">
        <span>
          共 {{ fileSummary.total }} 个文件（{{ formatBytes(fileSummary.size) }}），已上传到系统
          {{ fileSummary.uploaded }} 个（{{ formatBytes(fileSummary.uploadedSize) }}）
        </span>
        <div class="file-toolbar-right">
          <el-checkbox v-model="showMissing" @change="loadFiles">显示已删除的文件</el-checkbox>
          <el-button size="small" @click="loadFiles">刷新</el-button>
        </div>
      </div>
      <el-table v-loading="fileLoading" :data="files" size="small" stripe>
        <el-table-column prop="filename" label="文件名" min-width="200" show-overflow-tooltip />
        <el-table-column prop="title" label="标题" min-width="140" show-overflow-tooltip />
        <el-table-column label="大小" width="90">
          <template #default="{ row }">{{ formatBytes(row.size) }}</template>
        </el-table-column>
        <el-table-column label="时长" width="100">
          <template #default="{ row }">{{ formatDuration(row.duration_sec) }}</template>
        </el-table-column>
        <el-table-column label="录音时间" width="150">
          <template #default="{ row }">{{ formatDateTime(row.created) }}</template>
        </el-table-column>
        <el-table-column label="上传状态" width="180">
          <template #default="{ row }">
            <el-tag :type="uploadType(row)" size="small">{{ uploadLabel(row) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="处理状态" width="110">
          <template #default="{ row }">
            <el-tag v-if="row.recording_status" :type="statusType(row.recording_status)" size="small">
              {{ statusLabel(row.recording_status) }}
            </el-tag>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="删除状态" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <el-tag :type="deleteType(row)" size="small">{{ deleteLabel(row) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button size="small" text type="danger" :disabled="!canDelete(row)" @click="deleteFile(row)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!fileLoading && !files.length" description="设备还没有上报文件清单" :image-size="80" />
    </el-dialog>
  </div>
</template>

<style scoped>
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 18px;
}

.page-title {
  font-size: 18px;
  font-weight: bold;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.card-header-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.card-header-right {
  display: flex;
  gap: 4px;
}

.hint {
  font-size: 12px;
  line-height: 1.9;
  color: var(--el-text-color-regular);
}

.hint code {
  background: var(--el-fill-color-light);
  padding: 1px 5px;
  border-radius: 3px;
}

.secret-name {
  font-size: 13px;
  color: var(--el-text-color-secondary);
  margin-bottom: 6px;
}

.secret-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  background: var(--el-fill-color-light);
  border-radius: 4px;
  word-break: break-all;
}

.file-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--el-text-color-regular);
}

.file-toolbar-right {
  display: flex;
  align-items: center;
  gap: 12px;
}
</style>
