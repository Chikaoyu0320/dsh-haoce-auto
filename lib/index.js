/**
 * dsh-haoce-auto —— 好策（haoce.com）阅读任务 + 考试自动化。
 *
 * 阅读侧三个工具：
 *   haoce_books   列书 + 每本任务进度（只读，不改数据）
 *   haoce_run     刷书：模拟阅读 / 讨论 / 摘抄 / 报告 / 朗读
 *   haoce_status  环境自检：python、依赖、账号是否配好
 *
 * 考试侧两个工具：
 *   haoce_exam    考试全流程：列考场 / 看状态 / 签承诺 / 人脸 / 开考 / 按题库答题
 *   haoce_bank    题库管理：查看、校验、从一场考完的试卷反导出题库
 *
 * 实现：阅读走 python/runner.py，考试走 python/exam_runner.py，全部 JSON 进 JSON 出。
 *
 * 一条硬规矩：交卷权归人。haoce_exam 的 submit 动作默认直接拒绝，
 * 必须显式传 allowSubmit=true 才会执行。
 */
import fs from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

export const name = 'dsh-haoce-auto'

export const inject = ['tools', 'workingDirectory', 'webServer', 'llm', 'agentDefaultModel']

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PY_DIR = path.resolve(HERE, '..', 'python')
const RUNNER = path.join(PY_DIR, 'runner.py')
const EXAM_RUNNER = path.join(PY_DIR, 'exam_runner.py')
const DEFAULT_BANK = path.join(PY_DIR, 'exam_bank.json')

// 当前这版 DSH 要求每个工具声明 output { schema, render }。
// execute 仍然返回 { content, structuredContent }，这里原样把 content 当渲染结果。
const TEXT_OUTPUT = {
  schema: {
    type: 'object',
    properties: {
      content: { type: 'array', items: { type: 'object' } },
      structuredContent: { type: 'object' },
    },
    required: ['content'],
  },
  render: (_args, value) => value.content,
}

export function resolveConfig(raw) {
  const c = raw && typeof raw === 'object' ? raw : {}
  return {
    enabled: c.enabled !== false,
    phone: typeof c.phone === 'string' ? c.phone : '',
    password: typeof c.password === 'string' ? c.password : '',
    pythonPath: typeof c.pythonPath === 'string' ? c.pythonPath : '',
    // 默认只读，避免刚装完误刷
    defaultAction: c.defaultAction || 'list',
    durationPerChapter: Number(c.durationPerChapter) || 120,
    minInterval: Number(c.minInterval) || 3,
    // 默认走 WorkBuddy 订阅额度，不用单独配 key，开箱即用
    llmBackend: c.llmBackend || 'workbuddy',
    llmModel: c.llmModel || 'deepseek-v4.1-flash',
    llmBaseUrl: c.llmBaseUrl || '',
    llmApiKey: c.llmApiKey || '',
    // 朗读默认用 edge-tts（微软免费音色，不用 key）
    ttsBackend: c.ttsBackend || 'edge',
    ttsApiKey: c.ttsApiKey || '',
    ttsBaseUrl: c.ttsBaseUrl || '',
    ttsModelPath: c.ttsModelPath || '',
    ttsVoice: c.ttsVoice || 'en-US-EmmaNeural',
    ttsRate: c.ttsRate || '-5%',
    ffmpegPath: c.ffmpegPath || '',
    timeoutMs: Number(c.timeoutMs) || 3600000,
    logDir: c.logDir || '',
    // ---- 考试相关 ----
    // 题库路径。留空用 python/exam_bank.json
    bankPath: c.bankPath || '',
    // 题库匹配置信度门槛：high 只写完全确定的；mid 允许按选项文本重映射的；low 连只有字母的也写
    minConfidence: c.minConfidence || 'mid',
    // 设备标识。好策是单设备登录，同一 deviceId 反复登录会踢掉手机端，
    // 所以 token 会缓存到 python/exam_session.json，30 分钟内不重复登录
    deviceId: c.deviceId || '',
    // 交卷默认禁用，交卷权归人
    allowSubmit: c.allowSubmit === true,
    // 人脸图路径（可选）。不填就只调 face_compare，不上传原图
    faceImage: c.faceImage || '',
    // ---- 定位注入 ----
    // 预设落点名（python/geo.py 里的 PRESETS），或配 lat/lng 手填（WGS84）
    locationPreset: c.locationPreset || '示例点',
    locationLat: c.locationLat ?? '',
    locationLng: c.locationLng ?? '',
    // 上报坐标系：gcj（与 App 实际报文口径一致，默认）或 wgs
    locationCoord: c.locationCoord || 'gcj',
  }
}

/** 解析题库路径：配置 > 默认 */
function resolveBankPath(config, override) {
  if (override) return path.resolve(override)
  if (config.bankPath) return path.resolve(config.bankPath)
  return DEFAULT_BANK
}

/** 找能用的 python：配置 > DSH 运行时 > PATH */
function findPython(config) {
  const cands = []
  if (config.pythonPath) cands.push(config.pythonPath)
  const dshRuntime = path.join(
    process.env.USERPROFILE || process.env.HOME || '',
    '.dsh', 'dsh-runtimes', 'dsh-next-primary-runtime',
    'dependencies', 'python', 'python.exe',
  )
  cands.push(dshRuntime, 'python', 'python3')
  for (const c of cands) {
    if (!c) continue
    if (c === 'python' || c === 'python3') return c
    if (fs.existsSync(c)) return c
  }
  return 'python'
}

function ensureLogDir(config) {
  const dir = config.logDir || path.join(PY_DIR, 'logs')
  try {
    fs.mkdirSync(dir, { recursive: true })
  } catch {
    /* 目录建不了就退回临时目录，不阻断执行 */
    return null
  }
  return dir
}

/** 起 runner.py，把 payload 从 stdin 喂进去，收回 JSON */
function runRunner(config, payload) {
  return new Promise((resolve, reject) => {
    const py = findPython(config)
    const env = { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' }

    let child
    try {
      child = spawn(py, [RUNNER, '--stdin-json'], {
        cwd: PY_DIR,
        env,
        windowsHide: true,
      })
    } catch (e) {
      reject(new Error(`启动 python 失败：${e.message}`))
      return
    }

    let out = ''
    let err = ''
    let settled = false

    const timer = setTimeout(() => {
      if (settled) return
      settled = true
      try { child.kill() } catch { /* 已经退出了 */ }
      reject(new Error(`超时（${Math.round(config.timeoutMs / 1000)} 秒），已终止`))
    }, config.timeoutMs)

    child.stdout.on('data', (d) => { out += d.toString('utf8') })
    child.stderr.on('data', (d) => { err += d.toString('utf8') })

    child.on('error', (e) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      reject(new Error(`python 进程出错：${e.message}`))
    })

    child.on('close', (code) => {
      if (settled) return
      settled = true
      clearTimeout(timer)

      // runner 最后一行是 @@FIF 同款的整段 JSON；这里取最后一个能解析的 JSON 行
      const lines = out.split(/\r?\n/).filter((l) => l.trim())
      let parsed = null
      for (let i = lines.length - 1; i >= 0; i -= 1) {
        const s = lines[i].trim()
        if (!s.startsWith('{')) continue
        try {
          parsed = JSON.parse(s)
          break
        } catch {
          /* 不是 JSON，继续往上找 */
        }
      }

      const logDir = ensureLogDir(config)
      if (logDir) {
        const stamp = new Date().toISOString().replace(/[:.]/g, '-')
        try {
          fs.writeFileSync(path.join(logDir, `run-${stamp}.log`),
            `# exit=${code}\n# payload=${JSON.stringify({ ...payload, password: '***' })}\n\n## stdout\n${out}\n\n## stderr\n${err}`,
            'utf8')
        } catch { /* 写日志失败不影响结果 */ }
      }

      if (parsed) {
        resolve(parsed)
        return
      }
      reject(new Error(
        `runner 没有输出可解析的 JSON（exit=${code}）。stderr 尾部：${err.slice(-500) || '（空）'}`))
    })

    try {
      child.stdin.write(JSON.stringify(payload))
      child.stdin.end()
    } catch (e) {
      reject(new Error(`写入 stdin 失败：${e.message}`))
    }
  })
}

/** 把工具入参和插件配置合成 runner 的 payload */
function buildPayload(args, config) {
  const p = {
    phone: args.phone || config.phone,
    password: args.password || config.password,
    action: args.action || config.defaultAction,
    book: args.book || '',
    bookId: args.bookId || '',
    durationPerChapter: args.durationPerChapter ?? config.durationPerChapter,
    minInterval: args.minInterval ?? config.minInterval,
    llmBackend: args.llmBackend || config.llmBackend,
    llmModel: args.llmModel || config.llmModel,
    llmBaseUrl: args.llmBaseUrl || config.llmBaseUrl,
    llmApiKey: args.llmApiKey || config.llmApiKey,
    ttsBackend: args.ttsBackend || config.ttsBackend,
    ttsApiKey: args.ttsApiKey || config.ttsApiKey,
    ttsBaseUrl: args.ttsBaseUrl || config.ttsBaseUrl,
    ttsModelPath: args.ttsModelPath || config.ttsModelPath,
    ttsVoice: args.ttsVoice || config.ttsVoice,
    ttsRate: args.ttsRate || config.ttsRate,
    ffmpegPath: args.ffmpegPath || config.ffmpegPath,
    dryRun: args.dryRun === true,
    onlyUnfinished: args.onlyUnfinished !== false,
  }
  if (Array.isArray(args.tasks) && args.tasks.length) p.tasks = args.tasks
  if (args.listMine) p.listMine = String(args.listMine)
  if (args.deleteTopic) p.deleteTopic = String(args.deleteTopic)
  if (args.redoBelow) { p.redoBelow = Number(args.redoBelow); p.redoTag = args.redoTag || '3' }
  if (args.forceExtra) p.forceExtra = Number(args.forceExtra)
  if (!p.phone || !p.password) {
    throw new Error('缺少好策账号密码：在插件配置里填 phone/password，或调用时传入')
  }
  return p
}

/** 人话版书籍清单 */
function formatBooks(books) {
  if (!books || !books.length) return '（没有书）'
  return books.map((b, i) => {
    const t = b.tasks || {}
    const bits = []
    if (t['讨论']) {
      const d = t['讨论']
      bits.push(`讨论 帖${d.topicDone}/${d.topicNeed} 回${d.commentDone}/${d.commentNeed}`)
    }
    for (const k of ['摘抄', '报告', '朗读']) {
      if (t[k]) bits.push(`${k} ${t[k].done}/${t[k].need}`)
    }
    const tail = bits.length ? bits.join('  ') : '无任务'
    return `${i + 1}. ${b.title}${b.author ? `（${b.author}）` : ''}\n   ${tail}`
  }).join('\n')
}

export function apply(ctx, rawConfig) {
  const config = resolveConfig(rawConfig)
  if (!config.enabled) return

  // ---------- haoce_books ----------
  ctx.tools.register({
    name: 'haoce_books',
    output: TEXT_OUTPUT,
    description:
      '列出好策账号里所有书，以及每本书的讨论/摘抄/报告/朗读任务完成进度。只读，不改任何数据。',
    parameters: {
      type: 'object',
      properties: {
        phone: { type: 'string', description: '好策手机号，不填用插件配置里的' },
        password: { type: 'string', description: '好策密码，不填用插件配置里的' },
        book: { type: 'string', description: '只筛书名包含该关键词的书' },
      },
    },
    async execute(args = {}) {
      const payload = buildPayload({ ...args, action: 'list' }, config)
      const r = await runRunner(config, payload)
      const list = formatBooks(r.books)
      const who = r.user ? `${r.user.name || '?'} | ${r.user.school || '?'}` : '?'
      return {
        content: [{
          type: 'text',
          text: `${who}\n共 ${(r.books || []).length} 本书\n\n${list}`,
        }],
        structuredContent: r,
      }
    },
  })

  // ---------- haoce_run ----------
  ctx.tools.register({
    name: 'haoce_run',
    output: TEXT_OUTPUT,
    description:
      '刷好策的书。action=read 只跑模拟阅读；tasks 只跑讨论/摘抄/报告/朗读；all 两样都跑。'
      + '讨论/摘抄/报告需要 LLM 后端，朗读需要 TTS 后端，没配就会跳过。'
      + '建议先 dryRun=true 看计划。\n\n'
      + '【任务数量规则 — 别刷过头】\n'
      + '· 摘抄：要求 10 条就交 10 条。超额不加分，平台只按前 10 条算，刷到 20 条纯属浪费。\n'
      + '· 讨论：要求 1 帖就交 1 帖。多发不计入任务完成度，只在均分上有点用，一般不需要。\n'
      + '· 回复：要求 3 条就交 3 条。\n'
      + '· 朗读：固定 3 段，且平台限制上传 3 次，超了报 7054。\n'
      + '· 报告：只能交 1 篇，平台限制，超了报 7055。\n'
      + '· 阅读进度：模拟阅读跑一次读满 18 章就是 100%，不用重复跑。\n\n'
      + '【提分只靠改内容质量，不靠加数量】\n'
      + '判分看学术腔而不是篇幅：口语化写 116 词只有 71.5 分，正式学术英语写 271 词有 91.5 分。\n'
      + '所以要提高单项分，应该用 redoBelow 删掉旧的低分记录再重交，不是硬刷条数。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['list', 'read', 'tasks', 'all'],
          description:
            'read=只跑模拟阅读（上报阅读时长和章节进度，不需要 LLM/TTS）；'
            + 'tasks=只跑讨论/摘抄/报告/朗读（需要对应的 LLM 或 TTS 后端）；'
            + 'all=两样都跑；list=只看进度不动数据。',
        },
        book: { type: 'string', description: '书名关键词，模糊匹配。留空=处理全部书。' },
        bookId: {
          type: 'string',
          description: '精确指定书籍 ID（如 31934）。比书名可靠，书名可能重名或含特殊字符。',
        },
        tasks: {
          type: 'array',
          items: { type: 'string', enum: ['讨论', '摘抄', '报告', '朗读', '翻译'] },
          description:
            'action=tasks 或 all 时，要跑哪几类任务。默认 ["讨论","摘抄","报告"]。'
            + '朗读必须配 TTS 后端，否则自动跳过。',
        },
        durationPerChapter: {
          type: 'number',
          description:
            '模拟阅读时每章上报多少秒，默认 120。整本 18 章约需 36 分钟。'
            + '调小能快，但太快可能被平台判定异常，建议不低于 60。',
        },
        minInterval: {
          type: 'number',
          description:
            '两次请求之间的最小间隔秒数，默认 3。平台有频率限制，'
            + '低于 3 会触发错误 113「访问频率过快」，别往下调。',
        },
        dryRun: {
          type: 'boolean',
          description: 'true=只列出打算做什么，一条数据都不改。正式跑之前建议先开一次。',
        },
        listMine: {
          type: 'string',
          enum: ['0', '3', '5', '6'],
          description:
            '列出某一类下「我」发过的记录，含 topic_id 和音频时长（0=讨论 3=朗读 5=报告 6=摘抄）。'
            + '只读。用于找出需要删掉重交的那条。朗读页可用，摘抄页结构不同可能读不到。',
        },
        deleteTopic: {
          type: 'string',
          description:
            '删掉指定 topic_id 的提交（必须是自己发的）。'
            + '删除会释放任务名额，删完就能重新提交。不可恢复。',
        },
        redoBelow: {
          type: 'number',
          description:
            '提分用：先删掉自己最短的 N 条记录，再重新提交。'
            + '这是提高单项分的正确做法——不是加数量，是换掉低分的那几条。'
            + '必须配 redoTag 指明哪一类。',
        },
        redoTag: {
          type: 'string',
          enum: ['0', '3', '5', '6'],
          description: '配合 redoBelow，指明要重做哪一类（0=讨论 3=朗读 5=报告 6=摘抄）。',
        },
        phone: { type: 'string', description: '好策登录手机号。留空则用插件配置里存的那个。' },
        password: { type: 'string', description: '好策登录密码。留空则用插件配置里存的那个。' },
        llmBackend: {
          type: 'string',
          enum: ['workbuddy', 'openai', 'ollama', 'none'],
          description:
            '讨论/摘抄/报告的生成后端。'
            + 'workbuddy=走 WorkBuddy 订阅额度（腾讯 copilot 网关），不用单独买 key，需要 ~/.dsh/dsh-workbuddy/credentials.json 里有 token；'
            + 'openai=任何 OpenAI 兼容接口（DeepSeek、通义、智谱都算），要配 baseUrl + apiKey；'
            + 'ollama=本地模型；'
            + 'none=不生成，这三类任务会被跳过。',
        },
        llmModel: {
          type: 'string',
          description:
            '模型名，要和 llmBackend 对得上。'
            + 'workbuddy 用 deepseek-v4.1-flash；'
            + 'openai 后端填对应服务商的模型名，如 deepseek-chat、qwen-plus、gpt-4o-mini。',
        },
        llmBaseUrl: {
          type: 'string',
          description:
            '仅在 llmBackend=openai 时用，要带 /v1。'
            + '例：https://dashscope.aliyuncs.com/compatible-mode/v1（通义兼容端点）、'
            + 'https://api.deepseek.com/v1（DeepSeek 官方）。'
            + 'workbuddy 后端不用填，网关地址写死在 api/wb_llm.py 里。',
        },
        llmApiKey: {
          type: 'string',
          description:
            '仅在 llmBackend=openai 时用，对应上面接口的 key。'
            + 'workbuddy 后端从 credentials.json 自动读，不用传。',
        },
        ttsBackend: {
          type: 'string',
          enum: ['edge', 'api', 'qwen', 'none'],
          description:
            '朗读任务的语音后端。'
            + 'edge=微软 edge-tts，免费、不用 key、音色自然，推荐；'
            + 'api=OpenAI 兼容 TTS 接口，要 key；'
            + 'qwen=本地 Qwen3-TTS，要 4GB+ 显存并加载模型，慢；'
            + 'none=不做朗读任务。',
        },
        ttsVoice: {
          type: 'string',
          description:
            'edge 后端的音色名。默认 en-US-EmmaNeural（微软标签带 Clear，朗读分最高）。'
            + '其他可选：en-US-AriaNeural、en-US-AvaNeural、en-US-JennyNeural。',
        },
      },
    },
    async execute(args = {}) {
      const payload = buildPayload(args, config)
      const r = await runRunner(config, payload)

      if (r.error || r.ok === false) {
        return {
          content: [{ type: 'text', text: `跑了但没成：${r.error || '未知错误'}` }],
          structuredContent: r,
        }
      }

      const s = r.summary || {}

      // 工具型动作（列记录 / 删 / 重录）直接把 actions 里的事实讲出来
      if (r.actions) {
        const a = r.actions
        const bits = []
        if (a.mine) {
          bits.push(`你的提交（${a.mine.length} 条）：`)
          bits.push(...a.mine.map((x) => `  id=${x.topicId} 时长=${x.seconds ?? '?'}s`))
        }
        if (a.deleted) bits.push(`删除结果：${a.deleted.error === 0 ? '成功' : a.deleted.error_des}`)
        if (a.redone) bits.push(`已删待重录：${a.redone.join(', ')}`)
        return {
          content: [{ type: 'text', text: bits.join('\n') }],
          structuredContent: r,
        }
      }

      if (payload.dryRun) {
        const plan = (r.plan || []).map((p) => {
          const bits = []
          if (p.wouldRead) bits.push('模拟阅读')
          if (p.wouldTasks && p.wouldTasks.length) bits.push(p.wouldTasks.join('/'))
          return `· ${p.title}：${bits.join(' + ') || '无事可做'}`
        }).join('\n')
        return {
          content: [{
            type: 'text',
            text: `dry-run，没动数据。匹配 ${s.matched} 本：\n${plan}`,
          }],
          structuredContent: r,
        }
      }

      const rows = (r.results || []).map((x) =>
        `${x.ok ? '✓' : '✗'} ${x.title} / ${x.action}`
        + (x.seconds ? `（${x.seconds}s）` : '')
        + (x.ok ? '' : `　${x.reason || ''}`)).join('\n')

      return {
        content: [{
          type: 'text',
          text: `成功 ${s.done ?? 0} / 失败 ${s.failed ?? 0}，共处理 ${s.matched ?? 0} 本\n\n${rows || '（没有执行任何项）'}`,
        }],
        structuredContent: r,
      }
    },
  })

  // ---------- haoce_status ----------
  ctx.tools.register({
    name: 'haoce_status',
    output: TEXT_OUTPUT,
    description: '检查好策插件环境：python 能不能跑、runner 的 import 通不通、账号配了没。',
    parameters: { type: 'object', properties: {} },
    async execute() {
      const py = findPython(config)
      const code = `
import json, sys
sys.path.insert(0, r"${PY_DIR.replace(/\\/g, '\\\\')}")
r = {"python": sys.version.split()[0]}
try:
    from api.base import HaoceAPI, HaoceAccount
    r["apiBase"] = True
except Exception as e:
    r["apiBase"] = False
    r["apiBaseErr"] = str(e)[:200]
for mod, key in (("requests", "requests"), ("ollama", "ollama")):
    try:
        __import__(mod); r[key] = True
    except Exception:
        r[key] = False
print(json.dumps(r, ensure_ascii=False))
`
      const probe = await new Promise((resolve) => {
        const ch = spawn(py, ['-c', code], {
          cwd: PY_DIR,
          env: { ...process.env, PYTHONUTF8: '1' },
          windowsHide: true,
        })
        let o = ''
        let e = ''
        ch.stdout.on('data', (d) => { o += d.toString('utf8') })
        ch.stderr.on('data', (d) => { e += d.toString('utf8') })
        ch.on('close', () => resolve({ out: o, err: e }))
        ch.on('error', (err) => resolve({ out: '', err: err.message }))
      })

      let info = {}
      try {
        info = JSON.parse(probe.out.trim().split(/\r?\n/).pop() || '{}')
      } catch {
        info = { parseError: probe.err.slice(-300) }
      }

      const lines = [
        `python：${info.python || '调用失败'}`,
        `api.base 导入：${info.apiBase ? 'OK' : `失败（${info.apiBaseErr || '?'}）`}`,
        `requests：${info.requests ? 'OK' : '缺失'}　ollama：${info.ollama ? 'OK' : '没装（用 openai 后端就不需要）'}`,
        `账号：${config.phone ? `已配 ${config.phone}` : '未配'}`,
        `LLM 后端：${config.llmBackend}`,
        `TTS 后端：${config.ttsBackend}`,
        `runner：${fs.existsSync(RUNNER) ? '就绪' : '缺失'}`,
        `考试模块：${fs.existsSync(EXAM_RUNNER) ? '就绪' : '缺失'}`,
        `题库：${fs.existsSync(resolveBankPath(config)) ? resolveBankPath(config) : '还没建（答完一场可以反导出）'}`,
        `交卷：${config.allowSubmit ? '已放开' : '禁用（交卷权归人）'}`,
      ]
      return { content: [{ type: 'text', text: lines.join('\n') }], structuredContent: info }
    },
  })

  // ---------- 考试：起 exam_runner.py ----------
  function runExam(config, payload) {
    return new Promise((resolve, reject) => {
      const py = findPython(config)
      const env = {
        ...process.env,
        PYTHONUTF8: '1',
        PYTHONIOENCODING: 'utf-8',
      }
      // 别让系统代理拦国内直连（好策是国内站点，走代理常出 SSL EOF）
      for (const k of ['http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'all_proxy']) {
        delete env[k]
      }

      let child
      try {
        child = spawn(py, [EXAM_RUNNER, '--stdin-json'], {
          cwd: PY_DIR, env, windowsHide: true,
        })
      } catch (e) {
        reject(new Error(`启动 python 失败：${e.message}`))
        return
      }

      let out = ''
      let err = ''
      let settled = false
      const limitMs = Math.max(60000, Number(payload.timeoutMs) || 300000)

      const timer = setTimeout(() => {
        if (settled) return
        settled = true
        try { child.kill() } catch { /* 已退出 */ }
        reject(new Error(`考试动作超时（${Math.round(limitMs / 1000)} 秒）`))
      }, limitMs)

      child.stdout.on('data', (d) => { out += d.toString('utf8') })
      child.stderr.on('data', (d) => { err += d.toString('utf8') })

      child.on('error', (e) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        reject(new Error(`python 进程出错：${e.message}`))
      })

      child.on('close', (code) => {
        if (settled) return
        settled = true
        clearTimeout(timer)

        // exam_runner 在结果前打一行 @@EXAM_RESULT@@ 哨兵，取它后面那行
        let parsed = null
        const marker = out.lastIndexOf('@@EXAM_RESULT@@')
        const body = marker >= 0 ? out.slice(marker + '@@EXAM_RESULT@@'.length) : out
        const lines = body.split(/\r?\n/).filter((l) => l.trim())
        for (let i = lines.length - 1; i >= 0; i -= 1) {
          const s = lines[i].trim()
          if (!s.startsWith('{')) continue
          try { parsed = JSON.parse(s); break } catch { /* 继续往上找 */ }
        }

        const logDir = ensureLogDir(config)
        if (logDir) {
          const stamp = new Date().toISOString().replace(/[:.]/g, '-')
          try {
            fs.writeFileSync(
              path.join(logDir, `exam-${stamp}.log`),
              `# exit=${code}\n# payload=${JSON.stringify({ ...payload, password: '***' })}\n\n## stdout\n${out}\n\n## stderr\n${err}`,
              'utf8',
            )
          } catch { /* 写日志失败不影响结果 */ }
        }

        if (parsed) { resolve(parsed); return }
        reject(new Error(
          `考试 runner 没有输出可解析的 JSON（exit=${code}）。stderr 尾部：${err.slice(-600) || '（空）'}`))
      })

      try {
        child.stdin.write(JSON.stringify(payload))
        child.stdin.end()
      } catch (e) {
        reject(new Error(`写入 stdin 失败：${e.message}`))
      }
    })
  }

  // ---------- haoce_exam ----------
  ctx.tools.register({
    name: 'haoce_exam',
    output: TEXT_OUTPUT,
    description:
      '好策考试全流程：列考场、看状态、签诚信承诺、过人脸、开考、按题库答题。'
      + '默认不交卷 —— 交卷权归人，只有显式传 allowSubmit=true 才会交。\n\n'
      + '【推荐顺序】\n'
      + '1. action=list 看有哪些考场，记下 roomId 和 roomUserPaperId\n'
      + '2. action=select 看这场的人脸/承诺要求、submitMinLimit\n'
      + '3. action=promise 签诚信承诺（promiseState 要变 1）\n'
      + '4. action=face 过人脸（faceState 要变 1）\n'
      + '5. action=start 开考，拿计时\n'
      + '6. action=answer 按题库答题（先 dryRun=true 看计划）\n'
      + '7. 人自己在 App 里点交卷\n\n'
      + '【两个必踩的坑，已内置处理】\n'
      + '· 人脸：face/saveOriginalPhoto 返回 code 0 但不改 faceState，是假成功；'
      + '真正生效的是 userLog/save + actionType:face_compare\n'
      + '· 答题：content 传单字母（"B"）才判分，contentArray 只给多选题用。'
      + '单字母塞进 contentArray 会导致全卷 0 分\n\n'
      + '【选项乱序】题库存的是答案的选项文本，不是字母。答题时在当前卷的选项里'
      + '按文本反查字母，所以选项被重排也能对。只有题库里存纯字母、又没有当时的选项表时，'
      + '才会标成 low 置信度并被跳过（除非 minConfidence=low）。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['list', 'select', 'check', 'promise', 'location', 'userlog', 'userlog_batch', 'face', 'start', 'answer', 'status', 'submit'],
          description:
            'list=列考场；select=看详情和状态；check=开考前环境自检（只读，列出服务端会查的开关和未完成项）；'
            + 'promise=签承诺；location=上报定位（可注入坐标）；'
            + 'userlog=通用 userLog/save 上报（自定 actionType 与字段）；'
            + 'userlog_batch=批量上报多条（items 列表）；'
            + 'face=过人脸；start=开考；answer=按题库答题；status=查进度；submit=交卷（默认拒绝）。',
        },
        actionType: {
          type: 'string',
          description:
            'action=userlog 时要上报的日志类型：location / promise_accept / face_compare / '
            + 'screen_in / screen_out / screen_record / exit_fullscreen / simulator_detection / '
            + 'hook_detection / floating_detection / illegal_input / no_operation 等。',
        },
        fields: {
          type: 'object',
          description:
            'action=userlog 时附带的字段（如 {"content":"...","status":0,"eventId":"..."}）。'
            + 'content 里若要放 JSON 字符串，自己先序列化好。'
            + 'eventId 不传会自动生成（event-<base36毫秒>-<10位随机>）；'
            + 'screen_in/screen_out 不传 outTime 时默认补 1。',
        },
        content: {
          type: 'string',
          description: 'action=userlog 时的 content 字段（简写，等价于 fields.content）。',
        },
        status: {
          type: 'number',
          description: 'action=userlog 时的 status 字段（简写，等价于 fields.status）。',
        },
        confirm: {
          type: 'boolean',
          description:
            'action=userlog 时是否走 /api/v2/userLog/confirm（默认 false，走 save）。'
            + 'confirm 是 App 里确认一条日志用的接口，报文格式与 save 相同。',
        },
        items: {
          type: 'array',
          items: { type: 'object' },
          description:
            'action=userlog_batch 时的日志列表，每项形如 '
            + '{"actionType":"screen_in"} 或 {"actionType":"face_compare","status":0,"content":"ok"}。'
            + '每项可用 fields/content/status/confirm；eventId 不传自动生成。',
        },
        interval: {
          type: 'number',
          description: 'action=userlog_batch 时两条之间的间隔秒数，默认 0（不等待）。',
        },
        preset: {
          type: 'string',
          enum: ['示例点'],
          description:
            'action=location 时的预设落点（定位注入用）。默认取 geo.py PRESETS 里的示例点；请按自己实际情况增改 PRESETS。'
            + '这些点是高德（GCJ-02）取的，脚本按 App 的 wgs84 口径自动换算。',
        },
        lat: { type: 'number', description: 'action=location 时手动指定纬度（WGS84）。填了就不看 preset 的坐标。' },
        lng: { type: 'number', description: 'action=location 时手动指定经度（WGS84）。' },
        force: {
          type: 'boolean',
          description: 'action=location 时忽略考场定位范围校验，强行上报（默认 false，范围外会被拦下）。',
        },
        coord: {
          type: 'string',
          enum: ['wgs', 'gcj'],
          description: 'action=location 上报时用哪种坐标系，默认 gcj（与 App 实际报文口径一致）。',
        },
        roomId: {
          type: 'string',
          description: '考场 id（不是 paper id）。不填就自动挑进行中的那一场。',
        },
        roomUserPaperId: {
          type: 'string',
          description: '我的试卷实例 id。一般不用填，会自动从考场详情里取。',
        },
        keyword: {
          type: 'string',
          description: '有多场进行中时，按考场名关键词挑一场。',
        },
        bankPath: {
          type: 'string',
          description: '题库文件路径。不填用插件配置里的，再不然用 python/exam_bank.json。',
        },
        dryRun: {
          type: 'boolean',
          description: 'action=answer 时用：只出计划不写答案，看清每题的匹配来源和置信度。',
        },
        minConfidence: {
          type: 'string',
          enum: ['high', 'mid', 'low'],
          description:
            '题库匹配置信度门槛，默认 mid。'
            + 'high=只写完全确定的（uuid 或题干精确命中 + 选项文本完全一致）；'
            + 'mid=还允许「字母经选项文本重映射」的；'
            + 'low=连只有字母无法验证的也写。不确定就用 mid。',
        },
        faceImage: {
          type: 'string',
          description: '人脸图片绝对路径。可选，不填就只调 face_compare 上报。',
        },
        faceVerify: { type: 'boolean', description: 'true=带 faceImage 时先让服务器检测人脸，通过才报 status=0；默认 false=无照片绕过。' },
        allowSubmit: {
          type: 'boolean',
          description:
            '交卷开关。默认 false。只有显式传 true 且已过 submitMinLimit 才会真交卷。',
        },
        phone: { type: 'string', description: '好策手机号。留空用配置里的。' },
        password: { type: 'string', description: '好策密码。留空用配置里的。' },
      },
    },
    async execute(args = {}) {
      const payload = {
        action: args.action || 'list',
        phone: args.phone || config.phone,
        password: args.password || config.password,
        roomId: args.roomId || '',
        roomUserPaperId: args.roomUserPaperId || '',
        keyword: args.keyword || '',
        bankPath: resolveBankPath(config, args.bankPath),
        dryRun: args.dryRun === true,
        minConfidence: args.minConfidence || config.minConfidence,
        faceImage: args.faceImage || config.faceImage,
        faceVerify: args.faceVerify === undefined ? false : !!args.faceVerify,

        deviceId: config.deviceId,
        preset: args.preset || config.locationPreset || '示例点',
        lat: args.lat ?? config.locationLat ?? '',
        lng: args.lng ?? config.locationLng ?? '',
        coord: args.coord || config.locationCoord || 'gcj',
        force: args.force === true,
        actionType: args.actionType || '',
        fields: args.fields || {},
        content: args.content || '',
        status: args.status,
        confirm: args.confirm === true,
        items: Array.isArray(args.items) ? args.items : [],
        interval: args.interval ?? 0,
        // 交卷要「工具入参」和「插件配置」都允许，任一处关着就不交
        allowSubmit: args.allowSubmit === true && config.allowSubmit !== false,
        interval: 0.3,
      }
      if (!payload.phone || !payload.password) {
        return {
          content: [{ type: 'text', text: '缺少好策账号密码：在插件配置里填 phone/password，或调用时传入' }],
        }
      }

      const r = await runExam(config, payload)

      if (r.error) {
        return {
          content: [{ type: 'text', text: `考试动作失败：${r.error}` }],
          structuredContent: r,
        }
      }
      if (r.blocked) {
        return {
          content: [{ type: 'text', text: `已拦下：${r.reason}` }],
          structuredContent: r,
        }
      }

      const act = r.action
      if (act === 'list') {
        const rows = (r.exams || []).map((x) =>
          `· roomId=${x.roomId} paper=${x.roomUserPaperId} [${x.statusStr}] ${x.name}`
          + (x.score ? `　得分 ${x.score}` : '')).join('\n')
        return {
          content: [{ type: 'text', text: `共 ${r.total} 场：\n${rows}` }],
          structuredContent: r,
        }
      }

      if (act === 'check') {
        const bits = [
          `考场：${r.roomName || '?'}（roomId=${r.roomId}）`,
          `试卷：${r.paperName || '?'}　roomUserPaperId=${r.roomUserPaperId}`,
          `人脸：${String(r.faceState) === '1' ? '已通过' : '未通过'}　诚信承诺：${String(r.promiseState) === '1' ? '已签' : '未签'}`,
          `定位校验：${String(r.location) === '1' ? '开启' : '关闭'}　范围：${r.locationStr || '（未配置）'}`,
          `校园网：${r.campusNetwork?.campusNetworkLimit === '1' ? (r.campusNetwork?.passed ? '通过' : '未通过') : '未开启校验'}`,
          `检测开关：模拟器=${r.simulatorDetection} hook=${r.hookDetection} 悬浮窗=${r.floatingDetection} 屏幕固定=${r.screenLock} 切屏=${r.switchScreen} 抓拍=${r.capture}`,
          `开考次数：${r.remainingTimes}　交卷门槛：${r.submitMinLimit} 分钟　时限：${r.timeLimit} 分钟`,
        ]
        if ((r.issues || []).length) {
          bits.push('', '待处理：', ...r.issues.map((x) => `  · ${x}`))
        } else {
          bits.push('', '没有待处理项')
        }
        return { content: [{ type: 'text', text: bits.join('\n') }], structuredContent: r }
      }

      if (act === 'select' || act === 'status') {
        const bits = [
          `考场：${r.roomName || '?'}`,
          `试卷：${r.paperName || '?'}（${r.questionCount || '?'} 题 / ${r.paperScore || '?'} 分）`,
          `roomId=${r.roomId}　roomUserPaperId=${r.roomUserPaperId}`,
          `诚信承诺：${r.promiseState === '1' || r.promiseState === 1 ? '已签' : '未签'}`,
          `人脸：${r.faceState === '1' || r.faceState === 1 ? '已通过' : '未通过'}`,
        ]
        if (r.remainingTimes !== undefined) bits.push(`剩余开考次数：${r.remainingTimes}`)
        if (r.submitMinLimit !== undefined) bits.push(`交卷门槛：${r.submitMinLimit} 分钟`)
        if (act === 'status') {
          bits.push(`已用时：${r.usedMinutes} 分钟　剩余：${r.leftMinutes} 分钟`)
          bits.push(`答案：${r.filledAnswers} / ${r.savedAnswers} 条有内容`)
          bits.push(r.canSubmit
            ? '可以交卷了'
            : `还不能交卷，还需 ${Math.ceil((r.secondsToSubmit || 0) / 60)} 分钟`)
        }
        return { content: [{ type: 'text', text: bits.join('\n') }], structuredContent: r }
      }

      if (act === 'answer') {
        const written = (r.plan || []).filter((p) => p.status === 'written' || p.status === 'planned')
        const bad = (r.plan || []).filter((p) =>
          ['no-match', 'unresolved', 'low-confidence'].includes(p.status))
        const head = r.dryRun
          ? `dry-run，没写任何答案。${r.totalQuestions} 题，题库 ${r.bankEntries} 条`
          : `已写 ${r.written} 题，跳过 ${r.skipped} 题，服务端确认 ${r.savedOnServer} 条`
        const detail = written.slice(0, 40).map((p) =>
          `  ${p.index}. ${p.letter || ''}　[${p.confidence}] ${p.reason || ''}`).join('\n')
        const miss = bad.slice(0, 25).map((p) =>
          `  ${p.index}. ${p.status}　${p.reason || `匹配度 ${p.matchScore}`}`).join('\n')
        return {
          content: [{
            type: 'text',
            text: [
              head,
              detail ? `\n写入明细（前 40 条）：\n${detail}` : '',
              miss ? `\n没搞定（前 25 条）：\n${miss}` : '',
              r.note ? `\n${r.note}` : '',
            ].filter(Boolean).join('\n'),
          }],
          structuredContent: r,
        }
      }

      if (act === 'start') {
        return {
          content: [{
            type: 'text',
            text: `已开考。总时限 ${Math.round((r.timeLimit || 0) / 60)} 分钟，`
              + `剩余 ${r.leftMinutes} 分钟。${r.forbidden ? '⚠ 被禁考' : ''}`,
          }],
          structuredContent: r,
        }
      }

      if (act === 'location') {
        const head = r.dryRun
          ? '定位：dry-run，没上报（去掉 dryRun 才会调 userLog/save）'
          : `定位：${r.ok ? '上报成功（code=0）' : `失败 code=${r.code} ${r.msg || ''}`}`
        const rg = r.range
        const bits = [
          head,
          `落点：${r.preset}（${r.source}）　坐标系：${r.coord}`,
          `lat=${r.content?.latitude} lng=${r.content?.longitude}`,
          `地址：${r.content?.address || '?'}　${r.content?.provName || ''}${r.content?.cityName || ''}${r.content?.countyName || ''}`,
          rg ? `考场定位范围：${rg.inside ? '在范围内' : `范围外（${rg.reason}）`}` : '考场定位范围：未配置（不校验）',
          r.note || '',
        ]
        return { content: [{ type: 'text', text: bits.join('\n') }], structuredContent: r }
      }

      if (act === 'userlog') {
        const head = r.dryRun
          ? `userlog：dry-run，没上报（actionType=${r.actionType}）`
          : `userlog：${r.ok ? '上报成功（code=0）' : `失败 code=${r.code} ${r.msg || ''}`}　actionType=${r.actionType}`
        const f = r.fields && Object.keys(r.fields).length ? JSON.stringify(r.fields) : '（无附加字段）'
        return {
          content: [{
            type: 'text',
            text: [
              head,
              `roomId=${r.roomId}　roomUserPaperId=${r.roomUserPaperId}`,
              `接口：${r.endpoint || '/api/v2/userLog/save'}`,
              `字段：${f}`,
              r.note || '',
            ].join('\n'),
          }],
          structuredContent: r,
        }
      }

      if (act === 'userlog_batch') {
        const head = r.dryRun
          ? `userlog_batch：dry-run，没上报。共 ${r.total} 条`
          : `userlog_batch：成功 ${r.done} / 失败 ${r.failed}，共 ${r.total} 条`
        const rows = (r.results || []).map((x) =>
          `  ${x.index}. ${x.actionType || '?'}　${x.ok ? (x.dryRun ? '（dry-run）' : 'code=' + x.code) : (x.error || `code=${x.code} ${x.msg || ''}`)}`
          + (x.fields && Object.keys(x.fields).length ? `　${JSON.stringify(x.fields)}` : '')).join('\n')
        return {
          content: [{
            type: 'text',
            text: [
              head,
              `roomId=${r.roomId}　roomUserPaperId=${r.roomUserPaperId}`,
              rows,
            ].join('\n'),
          }],
          structuredContent: r,
        }
      }

      if (act === 'promise' || act === 'face') {
        return {
          content: [{
            type: 'text',
            text: `${act === 'promise' ? '签承诺' : '人脸'}：${r.ok ? '接口返回成功' : '失败'}\n`
              + `promiseState=${r.promiseState ?? '?'}　faceState=${r.faceState ?? '?'}\n`
              + (r.note || ''),
          }],
          structuredContent: r,
        }
      }

      return { content: [{ type: 'text', text: JSON.stringify(r, null, 1) }], structuredContent: r }
    },
  })

  // ---------- haoce_bank ----------
  ctx.tools.register({
    name: 'haoce_bank',
    output: TEXT_OUTPUT,
    description:
      '好策题库管理。三种用法：\n'
      + '· action=show  看题库里有什么（条目数、覆盖多少题）\n'
      + '· action=check 拿一场考完的试卷逐题对答案，看题库哪里缺、哪里错\n'
      + '· action=export 从已交卷的考试反导出题库（平台不给解析，只把 doRight=1 答对的题存库）\n\n'
      + '题库格式（存的是选项文本，不是字母，这样选项乱序也不怕）：\n'
      + '{\n'
      + '  "entries": [\n'
      + '    {"uuid":"2025112400377","stem":"What happened at a construction site?",\n'
      + '     "answer":"A man was pulled to safety after a building collapse.",\n'
      + '     "options":{"A":"...","B":"...","C":"...","D":"..."}}\n'
      + '  ]\n'
      + '}\n'
      + 'answer 可以给文本（推荐），也可以给文本数组（多选）。\n'
      + 'options 可选，但强烈建议填 —— 有它才能在题库只有字母时验证选项有没有被重排。',
    parameters: {
      type: 'object',
      properties: {
        action: {
          type: 'string',
          enum: ['show', 'check', 'export'],
          description: 'show=看题库；check=对答案查缺；export=从已交卷的考试反导出。',
        },
        bankPath: { type: 'string', description: '题库路径。留空用默认。' },
        outPath: {
          type: 'string',
          description: 'action=export 时的输出路径。留空就覆盖题库文件。',
        },
        roomId: {
          type: 'string',
          description: 'action=check/export 时指定考场。不填用最近一场已完成的。',
        },
        roomUserPaperId: {
          type: 'string',
          description: '指定试卷实例 id，比 roomId 精确。',
        },
        phone: { type: 'string', description: '好策手机号。留空用配置里的。' },
        password: { type: 'string', description: '好策密码。留空用配置里的。' },
      },
    },
    async execute(args = {}) {
      const bankPath = resolveBankPath(config, args.bankPath)
      const py = findPython(config)
      const env = { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' }
      for (const k of ['http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'all_proxy']) {
        delete env[k]
      }

      const script = `
import json, os, sys
sys.path.insert(0, r"${PY_DIR.replace(/\\/g, '\\\\')}")
for k in ('http_proxy','https_proxy','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','all_proxy'):
    os.environ.pop(k, None)
from exam_client import ExamClient
from exam_bank import normalize, similarity
from exam_runner import flatten_questions, load_bank

cfg = json.loads(sys.stdin.buffer.read().decode('utf-8'))
bank_path = cfg['bankPath']
action = cfg['action']
out = {'ok': False, 'action': action}

if action == 'show':
    entries = load_bank(bank_path) if os.path.exists(bank_path) else []
    out.update(ok=True, path=bank_path, exists=os.path.exists(bank_path), entries=len(entries),
               withOptions=sum(1 for e in entries if e.get('options')),
               withText=sum(1 for e in entries if e.get('answer')),
               withLetters=sum(1 for e in entries if e.get('answerLetters')),
               sample=[{'uuid': e.get('uuid'), 'stem': (e.get('stem') or '')[:60],
                        'answer': str(e.get('answer'))[:60]} for e in entries[:5]])
else:
    cli = ExamClient(cfg['phone'], cfg['password'])
    cli.login()
    paper_id = cfg.get('roomUserPaperId')
    room_id = cfg.get('roomId')
    if not paper_id:
        recs = cli.exam_list()
        if room_id:
            recs = [r for r in recs if str(r.get('roomId')) == str(room_id)]
        else:
            done = [r for r in recs if str(r.get('status')) == '3']
            recs = done or recs
        if not recs:
            raise SystemExit(json.dumps({'ok': False, 'error': '找不到可用考场'}))
        room_id = recs[0]['roomId']
        paper_id = recs[0]['roomUserPaperId']
    room_id = int(room_id) if room_id else None
    if not room_id:
        # 从列表里反查
        for r in cli.exam_list():
            if str(r.get('roomUserPaperId')) == str(paper_id):
                room_id = r['roomId']; break
    data = cli.exam_select(room_id)
    paper = (data.get('userPaper') or {}).get('paper') or {}
    qs = flatten_questions(paper)
    out['paperName'] = paper.get('paperName')
    out['questions'] = len(qs)

    entries = load_bank(bank_path) if os.path.exists(bank_path) else []
    if action == 'check':
        hit = miss = 0
        details = []
        for q in qs:
            key = q.get('uuid')
            found = next((e for e in entries if str(e.get('uuid')) == str(key)), None)
            if found:
                hit += 1
            else:
                miss += 1
                details.append({'index': q.get('index'), 'uuid': key,
                                'stem': (q.get('stem') or '')[:70]})
        out.update(ok=True, hit=hit, miss=miss, missing=details[:60])
    else:  # export —— 平台不下发 correctArray，用 doRight 反馈反推
        # 交卷后 examAnswer/list 的 doRight=1 表示我答对了。
        # 好策「演示专用」卷 viewPaperAnalysis=2 不给解析，correctArray 恒为空，
        # 所以唯一可靠信号是：把我答对的题，答案文本存进题库（verified=true）；
        # 答错的题不写入（写进去等于把错答案当对的）。
        saved = cli.answer_list(paper_id)
        judged = {}
        for x in saved:
            judged[str(x.get('questionUuid'))] = {
                'doRight': str(x.get('doRight')),
                'content': x.get('content') or x.get('contentArray'),
            }
        exported = []
        wrong = 0
        for q in qs:
            u = str(q.get('uuid'))
            j = judged.get(u)
            if not j or j['doRight'] != '1':
                wrong += 1
                continue
            got = j['content']
            if not got:
                continue
            opts = {str(l): t for l, t in (q.get('options') or [])}
            from exam_bank import resolve_question
            # 用当前选项表把字母翻成答案文本（存文本，不存字母）
            r = resolve_question(q, {'uuid': u, 'answerLetters': got, 'options': opts})
            ans = r.get('content') if r.get('ok') else got
            # resolve_question 返回的 content 是字母；这里要的是文本
            letters = got if isinstance(got, list) else list(str(got))
            texts = [opts.get(str(L)) for L in letters]
            ans_text = texts[0] if len(texts) == 1 else (texts if all(texts) else got)
            entry = {'uuid': u, 'stem': q.get('stem') or '', 'answer': ans_text,
                     'options': opts, 'section': q.get('section'), 'verified': True,
                     'source': 'platform_doRight'}
            if q.get('type') == 'sa':
                entry['answer'] = got
            exported.append(entry)
        target = cfg.get('outPath') or bank_path
        existing = load_bank(bank_path) if os.path.exists(bank_path) else []
        known = {str(e.get('uuid')) for e in existing}
        merged = list(existing) + [e for e in exported if str(e.get('uuid')) not in known]
        out.update(ok=True, exported=len(exported), wrong=wrong, bankPath=target,
                   totalAfterMerge=len(merged),
                   note='平台不给解析；只把 doRight=1 的题（答对的）答案文本存库，答错的跳过')
        os.makedirs(os.path.dirname(target) or '.', exist_ok=True)
        json.dump({'version': 1, 'entries': merged}, open(target, 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=1)
        out['writtenTo'] = target

print(json.dumps(out, ensure_ascii=False))
`
      const r = await new Promise((resolve, reject) => {
        const ch = spawn(py, ['-c', script], { cwd: PY_DIR, env, windowsHide: true })
        let o = ''
        let e = ''
        ch.stdout.on('data', (d) => { o += d.toString('utf8') })
        ch.stderr.on('data', (d) => { e += d.toString('utf8') })
        ch.on('close', () => {
          const lines = o.trim().split(/\r?\n/).filter(Boolean)
          for (let i = lines.length - 1; i >= 0; i -= 1) {
            try { resolve(JSON.parse(lines[i])); return } catch { /* 继续 */ }
          }
          reject(new Error(`题库动作失败：${e.slice(-500) || o.slice(-300) || '无输出'}`))
        })
        ch.on('error', (err) => reject(new Error(err.message)))
        ch.stdin.write(JSON.stringify({
          action: args.action || 'show',
          bankPath,
          outPath: args.outPath || '',
          roomId: args.roomId || '',
          roomUserPaperId: args.roomUserPaperId || '',
          phone: args.phone || config.phone,
          password: args.password || config.password,
        }))
        ch.stdin.end()
      })

      if (r.error) {
        return { content: [{ type: 'text', text: `题库动作失败：${r.error}` }], structuredContent: r }
      }
      if (r.action === 'show') {
        return {
          content: [{
            type: 'text',
            text: [
              `题库：${r.path}`,
              r.exists ? `共 ${r.entries} 条　有答案文本 ${r.withText}　有选项表 ${r.withOptions}　只有字母 ${r.withLetters}` : '文件还不存在',
              ...(r.sample || []).map((s) => `  · ${s.uuid} ${s.stem} → ${s.answer}`),
            ].join('\n'),
          }],
          structuredContent: r,
        }
      }
      if (r.action === 'check') {
        return {
          content: [{
            type: 'text',
            text: `${r.paperName}\n共 ${r.questions} 题，题库命中 ${r.hit}，缺 ${r.miss}`
              + ((r.missing || []).length
                ? `\n\n缺的题（前 ${r.missing.length} 条）：\n`
                  + r.missing.map((m) => `  ${m.index}. ${m.stem}`).join('\n')
                : ''),
          }],
          structuredContent: r,
        }
      }
      return {
        content: [{
          type: 'text',
          text: r.exported
            ? `从「${r.paperName}」导出 ${r.exported} 条，写入 ${r.writtenTo}`
            : `${r.note || '没导出任何条目'}（这场共 ${r.questions} 题）`,
        }],
        structuredContent: r,
      }
    },
  })

  // LLM 桥接：回答题库未命中的题（使用宿主 llm 服务，而非外部客户端）
  registerLlmBridge(ctx, config)
}

// ======================================================================
// LLM 桥接（给 gui/app.py 的答题兜底用）
// 用宿主自己的 llm 服务（与 DSH 对话同一套 provider/model），不再用工作台的客户端。
// 本地 HTTP：POST /dsh-haoce/llm  { "messages": [{"role":"user","content":"..."}] }
//           → {"ok":true,"text":"..."}
// ======================================================================

/** 取宿主默认模型（agentDefaultModel.currentSelection）。 */
function pickHostModel(ctx) {
  try {
    const svc = ctx.get?.('agentDefaultModel') ?? ctx.agentDefaultModel
    const sel = svc && typeof svc.currentSelection === 'function' ? svc.currentSelection() : null
    if (sel && sel.provider && sel.model) return { provider: sel.provider, model: sel.model }
  } catch { /* ignore */ }
  return null
}

/** 用宿主 llm.stream 跑一次纯文本问答，返回完整文本。 */
async function hostLlmAsk(ctx, messages, opts = {}) {
  const llm = ctx.get?.('llm') ?? ctx.llm
  if (!llm || typeof llm.stream !== 'function') throw new Error('宿主没有 llm 服务')
  const route = pickHostModel(ctx)
  if (!route) throw new Error('拿不到宿主默认模型（agentDefaultModel 为空）')
  // 尽量走 prepareCall 拿完整默认参数；失败则退回裸 stream
  let cfg = { provider: route.provider, model: route.model }
  try {
    const prepared = await llm.prepareCall({ ...cfg, maxTokens: opts.maxTokens ?? 2048, temperature: opts.temperature ?? 0.2 })
    if (prepared && prepared.config) cfg = { ...prepared.config }
  } catch { /* 用裸 route */ }

  const normalized = (messages || []).map((m) => {
    const content = typeof m.content === 'string'
      ? [{ type: 'text', text: m.content }]
      : Array.isArray(m.content) ? m.content : [{ type: 'text', text: String(m.content ?? '') }]
    return {
      role: m.role || 'user',
      id: globalThis.crypto?.randomUUID?.() ?? ('haoce-' + Math.random().toString(36).slice(2)),
      content,
      source: { kind: 'plugin', plugin: 'haoce-auto' },
    }
  })

  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), opts.timeoutMs ?? 120000)
  let text = ''
  try {
    for await (const chunk of llm.stream({
      ...cfg,
      provider: route.provider,
      model: route.model,
      messages: normalized,
      temperature: opts.temperature ?? 0.2,
      signal: controller.signal,
    })) {
      if (!chunk) continue
      if (chunk.type === 'text-delta') text += chunk.text ?? ''
      if (chunk.type === 'finish' && chunk.reason && chunk.reason.kind === 'error') {
        const f = chunk.reason.failure || {}
        throw new Error('模型报错：' + (f.message || f.code || '未知'))
      }
    }
  } finally {
    clearTimeout(timer)
  }
  return text.trim()
}

/** 把 /dsh-haoce/llm 挂到宿主 webServer 上（仅回环访问）。 */
function registerLlmBridge(ctx, config) {
  try { (ctx.logger?.info ?? console.log)('[haoce] llm bridge registering on /dsh-haoce/llm') } catch {}
  const handler = async (request, response, next) => {
    try {
      const urlPath = String(request.url || '').split('?')[0]
      if (urlPath !== '/dsh-haoce/llm') return next?.()
      if (request.method !== 'POST') {
        response.writeHead(405, { 'Content-Type': 'application/json' })
        response.end(JSON.stringify({ ok: false, error: 'POST only' }))
        return
      }
      // 只允许本机回环调用
      const remote = request.socket?.remoteAddress || ''
      if (!(remote === '127.0.0.1' || remote === '::1' || remote === '::ffff:127.0.0.1')) {
        response.writeHead(403, { 'Content-Type': 'application/json' })
        response.end(JSON.stringify({ ok: false, error: 'loopback only' }))
        return
      }
      let raw = ''
      for await (const part of request) raw += part
      let body = {}
      try { body = raw ? JSON.parse(raw) : {} } catch { body = {} }
      const messages = Array.isArray(body.messages) ? body.messages : []
      if (messages.length === 0) {
        response.writeHead(400, { 'Content-Type': 'application/json' })
        response.end(JSON.stringify({ ok: false, error: 'messages required' }))
        return
      }
      const text = await hostLlmAsk(ctx, messages, {
        maxTokens: Number(body.maxTokens) || 2048,
        temperature: Number.isFinite(Number(body.temperature)) ? Number(body.temperature) : 0.2,
        timeoutMs: Number(body.timeoutMs) || 120000,
      })
      response.writeHead(200, { 'Content-Type': 'application/json' })
      response.end(JSON.stringify({ ok: true, text }))
    } catch (e) {
      response.writeHead(500, { 'Content-Type': 'application/json' })
      response.end(JSON.stringify({ ok: false, error: String(e && e.message ? e.message : e) }))
    }
  }
  ctx.inject(['webServer'], (host) => {
    return host.effect(() => host.webServer.register({
      kind: 'exact',
      path: '/dsh-haoce/llm',
      auth: 'anonymous',
      handler,
    }, 'haoce llm bridge'))
  })
}
