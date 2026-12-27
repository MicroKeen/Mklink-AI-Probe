'use strict'

const $ = id => document.getElementById(id)
const dates = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const errors = {
  invalid_email: '请输入有效的邮箱地址。',
  email_taken: '这个邮箱已注册，无需签发注册码。',
  invalid_credentials: '管理员密钥无效，请重新输入。',
  invalid_token: '登录已过期，请重新登录。',
  rate_limited: '操作过于频繁，请稍后重试。同一邮箱每 60 秒可签发一次。',
  not_found: '没有找到用户，请刷新列表。',
  forbidden: '访问受限，请从官网管理后台进入。',
  invalid_request: '提交的信息有误，请检查后重试。',
  unavailable: '服务暂时不可用，请稍后重试。',
}
let page = 1
let query = ''
let busy = false
let expiryTimer
let changeTarget

function date(seconds) {
  return seconds == null ? '时间未记录' : dates.format(seconds * 1000)
}

function bytes(n) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let i = 0
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return Number(n.toFixed(i > 0 ? 2 : 0)) + ' ' + units[i]
}

function node(tag, value, className = '') {
  const el = document.createElement(tag)
  el.className = className
  el.textContent = value
  return el
}

function amount(n, label) {
  const cell = node('td', bytes(n))
  cell.title = n.toLocaleString('zh-CN') + ' 字节'
  if (label) cell.dataset.label = label
  return cell
}

async function api(path, data) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 12000)
  try {
    const response = await fetch('./api/' + path, {
      signal: controller.signal, cache: 'no-store', credentials: 'same-origin',
      mode: 'same-origin', redirect: 'error',
      ...(data === undefined ? {} : {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      }),
    })
    if (response.status === 401) {
      throw new Error(path === 'login' ? 'invalid_credentials' : 'invalid_token')
    }
    if (response.status === 429) throw new Error('rate_limited')
    const result = await response.json()
    if (!response.ok) throw new Error(result.detail)
    return result
  } finally {
    clearTimeout(timer)
  }
}

function clearCode() {
  clearInterval(expiryTimer)
  $('recipient').textContent = $('code').textContent = $('expiry').textContent = ''
  $('result').hidden = true
  $('generate').hidden = false
  $('generate').reset()
  $('copy').textContent = '复制'
  $('issue-error').textContent = ''
}

function clearDetails() {
  $('stats').hidden = true
  $('account').textContent = $('profile').textContent = $('detail-error').textContent = ''
  $('usage').replaceChildren()
  $('sessions').replaceChildren()
}

function signedOut(reason = '') {
  document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close())
  clearCode()
  clearDetails()
  $('login').reset()
  $('query').value = query = ''
  page = 1
  changeTarget = null
  $('rows').replaceChildren()
  for (const el of document.querySelectorAll('dd, #target, #count, #updated, #message')) {
    el.textContent = ''
  }
  $('loading').hidden = $('console').hidden = $('logout').hidden = true
  $('access').hidden = false
  $('login-error').textContent = reason
  $('key').focus()
}

async function run(task, feedback = 'message') {
  if (busy) return
  busy = true
  const output = $(feedback)
  output.textContent = ''
  $('message').classList.remove('error')
  const buttons = document.querySelectorAll('button:enabled')
  buttons.forEach(button => { button.disabled = true })
  try {
    await task()
  } catch (error) {
    if (error.message === 'invalid_token') {
      signedOut($('loading').hidden ? errors.invalid_token : '')
    } else {
      const message = Object.hasOwn(errors, error.message) ? errors[error.message] : errors.unavailable
      if ($('console').hidden) signedOut(message)
      else {
        if (feedback === 'detail-error') $('profile').textContent = ''
        output.classList.add('error')
        output.textContent = message
      }
    }
  } finally {
    busy = false
    buttons.forEach(button => { button.disabled = false })
    $('prev').disabled = page <= 1
    $('next').disabled = page >= Number($('next').dataset.pages || 1)
  }
}

function viewUser(user) {
  const row = document.createElement('tr')
  const email = node('td', user.email)
  email.append(node('small', date(user.created_at)))
  const status = document.createElement('td')
  status.append(node('span', user.disabled ? '已停用' : '正常', user.disabled ? 'badge disabled' : 'badge'))
  if (user.active) status.append(node('small', '协助中'))
  const sessions = node('td', user.sessions)
  sessions.dataset.label = '会话数'
  const actions = document.createElement('td')
  const details = node('button', '详情', 'plain')
  details.addEventListener('click', () => showDetails(user))
  const change = node('button', user.disabled ? '恢复' : '停用', user.disabled ? 'plain' : 'plain danger')
  change.addEventListener('click', () => {
    changeTarget = { id: user.id, disabled: !user.disabled }
    $('change-title').textContent = user.disabled ? '恢复账号' : '停用账号'
    $('target').textContent = user.email
    $('consequence').textContent = user.disabled
      ? '恢复后，用户可以重新登录。之前的登录凭证仍然无效。'
      : '停用后将撤销该账号的所有登录凭证，中断正在进行的协助。会话和流量记录会保留。'
    $('confirm').textContent = user.disabled ? '确认恢复' : '确认停用'
    $('confirm').classList.toggle('danger', !user.disabled)
    $('change-error').textContent = ''
    $('change').showModal()
  })
  actions.append(details, change)
  row.append(email, status, sessions, amount(user.today, '今日流量'), amount(user.month, '本月流量'),
    amount(user.total, '累计流量'), actions)
  return row
}

async function load(target = page, search = query) {
  const result = await api('users?' + new URLSearchParams({ q: search, page: target }))
  const pages = Math.max(1, Math.ceil(result.total / result.page_size))
  if (target > pages) return load(pages, search)
  const summary = result.summary
  $('users').textContent = summary.users
  $('disabled').textContent = '停用 ' + summary.disabled
  $('active').textContent = summary.active
  for (const key of ['today', 'month', 'total']) $(key).textContent = bytes(summary[key])
  $('updated').textContent = '更新于 ' + dates.format(Date.now()) + ' · 北京时间'
  $('rows').replaceChildren(...result.users.map(viewUser))
  $('empty').hidden = result.users.length > 0
  $('empty').textContent = search ? '没有找到匹配的邮箱。' : '暂无用户，请先签发注册码。'
  $('count').textContent = '共 ' + result.total + ' 人 · 第 ' + result.page + ' / ' + pages + ' 页'
  $('next').dataset.pages = pages
  page = result.page
  query = search
  $('access').hidden = $('loading').hidden = true
  $('console').hidden = $('logout').hidden = false
}

function showDetails(user) {
  clearDetails()
  $('account').textContent = user.email
  $('profile').textContent = '正在读取…'
  $('detail').showModal()
  run(async () => {
    const info = await api('users/' + encodeURIComponent(user.id))
    $('profile').textContent = [
      info.disabled ? '已停用' : '正常', info.online ? '登录凭证有效' : '无有效登录凭证',
      info.active ? '协助中' : '无进行中会话',
      info.created_at == null ? '注册时间未记录' : '注册于 ' + date(info.created_at),
    ].join(' · ')
    for (const [key, label] of [['today', '今日'], ['month', '本月']]) {
      const data = info.usage[key]
      const tr = document.createElement('tr')
      tr.append(node('td', label), amount(data.sent, '发送'), amount(data.received, '接收'), amount(data.attributed, '归属该账号'))
      $('usage').append(tr)
    }
    for (const session of info.usage.sessions) {
      const tr = document.createElement('tr')
      const period = node('td', date(session.started_at))
      period.append(node('small', session.ended_at == null ? '进行中' : date(session.ended_at)))
      tr.append(period, node('td', session.role === 'engineer' ? '工程师' : '现场'),
        amount(session.sent, '发送'), amount(session.received, '接收'), amount(session.attributed, '归属该账号'))
      $('sessions').append(tr)
    }
    $('no-sessions').hidden = info.usage.sessions.length > 0
    $('stats').hidden = false
  }, 'detail-error')
}

$('login').addEventListener('submit', event => {
  event.preventDefault()
  run(async () => {
    const key = $('key').value.trim()
    $('key').value = ''
    await api('login', { key })
    await load()
  }, 'login-error')
})
$('logout').addEventListener('click', () => run(async () => {
  await api('logout', {})
  signedOut()
}))
$('refresh').addEventListener('click', () => run(() => load()))
$('search').addEventListener('submit', event => {
  event.preventDefault()
  run(() => load(1, $('query').value.trim()))
})
$('prev').addEventListener('click', () => run(() => load(page - 1)))
$('next').addEventListener('click', () => run(() => load(page + 1)))
$('confirm').addEventListener('click', () => run(async () => {
  await api('status', changeTarget)
  const disabled = changeTarget.disabled
  $('change').close()
  $('message').textContent = disabled ? '账号已停用。' : '账号已恢复，用户需重新登录。'
  try {
    await load()
  } catch (error) {
    if (error.message === 'invalid_token') throw error
    $('message').textContent += ' 列表更新失败，请刷新。'
  }
}, 'change-error'))

$('open-issue').addEventListener('click', () => {
  clearCode()
  $('issue').showModal()
  $('email').focus()
})
$('generate').addEventListener('submit', event => {
  event.preventDefault()
  run(async () => {
    const start = Date.now()
    const result = await api('issue', { email: $('email').value.trim() })
    $('recipient').textContent = result.email
    $('code').textContent = result.code
    $('generate').hidden = true
    $('result').hidden = false
    const deadline = start + result.ttl * 1000
    function tick() {
      const seconds = Math.ceil((deadline - Date.now()) / 1000)
      if (seconds <= 0) {
        clearCode()
        $('issue-error').textContent = '注册码已过期，请重新签发。'
        return
      }
      $('expiry').textContent = '剩余 ' + Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒'
    }
    expiryTimer = setInterval(tick, 1000)
    tick()
  }, 'issue-error')
})
$('copy').addEventListener('click', async () => {
  const code = $('code').textContent
  if (!code) return
  try {
    await navigator.clipboard.writeText(code)
    if ($('code').textContent === code) $('copy').textContent = '已复制'
  } catch {
    if ($('code').textContent === code) $('issue-error').textContent = '无法访问剪贴板，请选中注册码手动复制。'
  }
})
$('another').addEventListener('click', () => {
  clearCode()
  $('email').focus()
})
$('issue').addEventListener('close', clearCode)
$('change').addEventListener('close', () => {
  changeTarget = null
  $('target').textContent = ''
})
$('detail').addEventListener('close', clearDetails)
document.querySelectorAll('dialog').forEach(dialog => {
  dialog.querySelector('.close').addEventListener('click', () => dialog.close())
  dialog.addEventListener('cancel', event => {
    if (busy) event.preventDefault()
  })
})
window.addEventListener('pagehide', () => signedOut())
window.addEventListener('pageshow', event => {
  if (event.persisted) window.location.reload()
})
run(() => load())
