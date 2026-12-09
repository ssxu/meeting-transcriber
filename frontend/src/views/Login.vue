<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '../api'

const router = useRouter()
const password = ref('')
const loading = ref(false)
const captchaRequired = ref(false)
const captchaId = ref('')
const captchaImage = ref('')
const captchaCode = ref('')

async function refreshCaptcha() {
  const res = await api.captcha()
  captchaId.value = res.captcha_id
  captchaImage.value = res.image
  captchaCode.value = ''
}

async function handleLogin() {
  if (!password.value) {
    ElMessage.warning('请输入密码')
    return
  }
  if (captchaRequired.value && !captchaCode.value.trim()) {
    ElMessage.warning('请输入验证码')
    return
  }
  loading.value = true
  try {
    const res = await api.login(
      password.value,
      captchaRequired.value ? captchaId.value : null,
      captchaRequired.value ? captchaCode.value : null
    )
    localStorage.setItem('mt_token', res.token)
    ElMessage.success('登录成功')
    const redirect = router.currentRoute.value.query.redirect || '/'
    router.push(redirect)
  } catch (e) {
    if (e._captchaRequired) {
      captchaRequired.value = true
      await refreshCaptcha()
      ElMessage.error(e._msg || '密码错误次数过多，请输入验证码')
    } else {
      ElMessage.error(e._msg || '登录失败')
    }
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-wrapper">
    <el-card style="width: 380px">
      <template #header>
        <span style="font-size: 18px; font-weight: bold">🎙️ 会议转录平台</span>
      </template>
      <div style="display: flex; flex-direction: column; gap: 16px">
        <span style="font-size: 13px; color: var(--el-text-color-secondary); text-align: center">
          请输入密码登录
        </span>
        <el-input
          v-model="password"
          type="password"
          placeholder="密码"
          show-password
          @keyup.enter="handleLogin"
        />
        <template v-if="captchaRequired">
          <div style="display: flex; gap: 12px; align-items: center">
            <el-input
              v-model="captchaCode"
              placeholder="验证码"
              maxlength="6"
              style="flex: 1"
              @keyup.enter="handleLogin"
            />
            <img
              v-if="captchaImage"
              :src="captchaImage"
              alt="验证码"
              title="点击刷新"
              style="width: 120px; height: 40px; cursor: pointer"
              @click="refreshCaptcha"
            />
          </div>
          <span style="font-size: 13px; color: var(--el-color-warning)">
            密码错误次数过多，请输入验证码
          </span>
        </template>
        <el-button
          type="primary"
          :loading="loading"
          @click="handleLogin"
        >登录</el-button>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.login-wrapper {
  display: flex;
  justify-content: center;
  align-items: center;
  min-height: 80vh;
}
</style>
