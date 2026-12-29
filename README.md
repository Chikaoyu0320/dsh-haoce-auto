# dsh-haoce-auto

好策（haoce.com）阅读任务 + 考试自动化。把社区那个 Python 逆向项目包成了 DSH 插件，JSON 进 JSON 出，不弹交互、不用手点。

> **开源版说明**
> - 本仓库只含**代码**。账号 / 密码 / token / 考试记录 / 客户资料一律没有入库，也**不要**往这里放。
> - `python/geo.py` 的 `PRESETS` 只带一个**示例坐标**；真实考场位置、考试 swagger 之外的私有数据都要你自己填。
> - `python/exam_bank.json` 只有 12 条**公开示例题**（2018-12 四级第二套）。真实考试的题库请用 `haoce_exam {action:"export"}` 从你自己已交卷的卷子里导出，或按格式自己整理。
> - 默认 `deviceId` 是占位符 `000000000000000`；用自己的手机 deviceId（配置项 `deviceId` 或环境变量 `HAOCE_DEVICE_ID`）。
> - `python/exam_session.json`、`gui/accounts.json` 等已在 `.gitignore` 里，永远不要提交。


```
阅读侧：
  haoce_books    列书 + 每本的任务进度（只读）
  haoce_run      刷：模拟阅读 / 讨论 / 摘抄 / 报告 / 朗读
  haoce_status   环境自检

考试侧：
  haoce_exam     考试全流程：列考场 / 状态 / 签承诺 / 人脸 / 开考 / 按题库答题
  haoce_bank     题库管理：查看 / 对答案查缺 / 从已交卷考试反导出
```

**交卷权归人**：`haoce_exam` 的 `submit` 动作默认直接拒绝，必须显式传 `allowSubmit=true` 才执行。插件只答不交。

## 能刷什么

| 任务 | 平台 tag | 数量上限 | 需要什么 | 说明 |
|---|---|---|---|---|
| 模拟阅读 | — | 跑一次即可 | 无 | 上报章节进度，整本读完就是 100% |
| 讨论 | 0 | **1 帖**（回复 3 条） | LLM | 生成主题帖 + 回复，引用真实原文 |
| 朗读 | 3 | **3 段，平台硬限制** | TTS | 合成语音上传 MP3，超了报 7054 |
| 报告 | 5 | **1 篇，平台硬限制** | LLM | 读书报告，超了报 7055 |
| 摘抄 | 6 | **10 条** | LLM | 原文摘抄 + 赏析点评 |

核心是复刻了 App 的 `doViewV2` 上报签名（MD5），进度才会被服务端认。

## ⚠️ 数量规则：别刷过头

**这是最容易做错的地方。**

平台只按前 N 条算分，超出的部分不进成绩：

- **摘抄**：要求 10 条就交 10 条。实测刷到 20 条，分数一栏没变。
- **讨论**：要求 1 帖就交 1 帖。多发不增完成度，只在均分上有点用。
- **回复**：要求 3 条就交 3 条。
- **朗读**：固定 3 段，第 4 次上传直接报 `7054 已超上传次数`。
- **报告**：只能 1 篇，第 2 次报 `7055 您已经提交过了`。
- **阅读进度**：模拟阅读跑一次读满全部章节就是 100%，不用重复跑。

### 要提分怎么办

**不是加数量，是换掉低分的那几条。**

```json
{ "action": "tasks", "redoBelow": 3, "redoTag": "3" }
```

这会把你自己「最短的 3 条朗读」删掉，然后重新生成提交。
删除会释放名额，所以删完还能补回来。

`forceExtra` 参数默认是 0，意思是**绝不超额**。留着它只是为了保留能力，
正常刷书不要传。

## LLM 后端怎么选

讨论 / 摘抄 / 报告需要 LLM 生成内容。四选一：

| 后端 | 花什么 | 要配什么 | 说明 |
|---|---|---|---|
| `workbuddy` | WorkBuddy 订阅额度 | 无（自动读 token） | **默认，开箱可用** |
| `openai` | 对应服务商 API 额度 | baseUrl + apiKey | 任何 OpenAI 兼容接口 |
| `ollama` | 免费（本地算力） | 装 Ollama 下模型 | 7B 模型质量一般 |
| `none` | — | — | 这三类任务跳过 |

### workbuddy（默认）

走腾讯 copilot 网关，地址写死在 `api/wb_llm.py`：

```
https://copilot.tencent.com/v2/chat/completions
鉴权：~/.dsh/dsh-workbuddy/credentials.json 里的 WORKBUDDY_CN_TOKEN
模型：deepseek-v4.1-flash
```

消耗 WorkBuddy 订阅额度，不用单独买 key。实测可用。

### openai

标准 OpenAI `/chat/completions` 协议，接哪家都行，要自己配三个值：

| 服务商 | baseUrl | model |
|---|---|---|
| DeepSeek 官方 | `https://api.deepseek.com/v1` | `deepseek-chat` |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 智谱 | `https://open.bigmodel.cn/api/paas/v4` | `glm-4` |
| 月之暗面 | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` |

`llmApiKey` 填对应服务商的 key（通常 `sk-` 开头）。

## TTS 后端怎么选

朗读任务需要 TTS 合成音频。四种：

| 后端 | 花什么 | 要配什么 | 说明 |
|---|---|---|---|
| `edge` | 免费 | 无 | **默认**，微软 edge-tts，音色自然 |
| `api` | 按量付费 | baseUrl + apiKey | OpenAI 兼容 TTS 接口 |
| `qwen` | 免费 | 4GB+ 显存 | 本地 Qwen3-TTS，加载慢 |
| `none` | — | — | 朗读任务跳过 |

音色默认 `en-US-EmmaNeural`（微软标签带 **Clear**，朗读分最高），
语速 `-5%`。可选其他：`en-US-AriaNeural`、`en-US-AvaNeural`、`en-US-JennyNeural`。

## 安装

```bat
dsh plugin --profile desktop add "link:<你的目录>\dsh-haoce-auto"
```

然后 `~/.dsh/profiles/desktop/package.json`：

- `dependencies` 加 `"dsh-haoce-auto": "link:<你的目录>/dsh-haoce-auto"`
- `dsh.profile.bundles` 加 `"dsh-haoce-auto"`

**还要在 `node_modules` 里建链接**，否则 DSH 加载不到（这个坑踩过）：

```bat
cd C:\Users\<用户名>\.dsh\profiles\desktop\node_modules
mklink /J dsh-haoce-auto <你的目录>\dsh-haoce-auto
```

重启 DSH 生效。三个工具会出现在工具列表：`haoce_books` / `haoce_run` / `haoce_status`。


## 环境依赖

- Python 3.10+（本机用 DSH 自带运行时；GUI 需要 tkinter）
- pip：`requests`、`cryptography`、`pymupdf`（仅生成 PDF 用到，可不装）
- Node.js 22+（DSH 插件宿主）
- 可选：`edge-tts`（朗读任务）、`ffmpeg`（音频转码）

插件会按以下顺序找 Python：配置 `pythonPath` → `%USERPROFILE%\.dsh\dsh-runtimes\dsh-next-primary-runtime\dependencies\python\python.exe` → `python`。GUI 启动器 `gui/launch.vbs` 同理（可用环境变量 `HAOCE_PYTHON` 指定 `pythonw.exe`）。

## 配置

账号填插件配置里，或者每次调用时传：

```json
{ "phone": "手机号", "password": "密码" }
```

**默认 `defaultAction: list`**——刚装完只列书，不会动数据。确认能看到自己的书了再改。

LLM（讨论/摘抄/报告要用）：

```json
{ "llmBackend": "openai", "llmModel": "deepseek-chat",
  "llmBaseUrl": "https://api.deepseek.com/v1", "llmApiKey": "sk-xxx" }
```

任何 OpenAI 兼容接口都行（DeepSeek、智谱、月之暗面、本地 Ollama 的兼容端口）。不想配就 `none`，那三类任务会被跳过，只跑模拟阅读。

## 用法

先看有哪些书、各剩多少：

```
haoce_books
```

刷之前先看计划，不动数据：

```
haoce_run { "action": "all", "dryRun": true }
```

真刷：

```
haoce_run { "action": "read" }                                  # 只刷阅读时长
haoce_run { "action": "tasks", "tasks": ["讨论", "摘抄"] }        # 只刷指定任务
haoce_run { "action": "all" }                                   # 全刷
haoce_run { "action": "read", "book": "活着" }                   # 只刷书名含「活着」的
haoce_run { "action": "read", "bookId": "123456" }              # 精确指定
```

## 踩过的坑

### 1. 判分标准：学术腔 > 学生口语

**这是最能提分的一条。**

实测同一本书、同样的题目：

| 写法 | 词数 | 分数 |
|---|---|---|
| 「语气自然像学生、不要 AI 腔」 | 116 | 7150 |
| 同风格重写 | 273 | 8250 |
| **正式学术英语**（In an age wherein… / It is undeniable that…） | 271 | **9150** |

拿 9250 的样本全是这种调子：

> In an age wherein digital terminals inundate ordinary citizens with unfiltered information of mixed quality, the massive data stream which people take for granted as a tool for self‑improvement has spawned subtle yet profound mental predicaments…

所以要：高级词汇、复杂从句、学术连接词（moreover / nevertheless / consequently）、分析而非叙述个人感受、不用缩写和俚语。

**词数不是唯一因素。** 200 词左右能到 9250，但口语化写 273 词只有 8250。超过 500 词反而掉到 4900。

### 2. 朗读音频的字段名是 `time`

平台网页版录音脚本是 `haoce.recorder.js`，它的 `sendFile()` 长这样：

```js
fd.append("file", fileblob, "123.mp3");   // 文件名固定 123.mp3
fd.append('topic_info', conf.topic_info);
fd.append('tag_id', 3);
fd.append('word_cnt', DR.wordCount(conf.topic_info));
fd.append('book_id', conf.book_id);
fd.append('time', obj.time);              // ← 时长字段叫 time
```

上游传的是 `playtime` + `audio_time`，平台读不到 `time` 就当 0 秒，
所以不管你音频多长都报「有效朗读时长太短了，保证在3秒以上」。

绕了很久才定位：转 AMR、换安卓 UA、换容器格式全试过，问题从头到尾只是字段名。

### 3. 朗读段落要选整段，别按词数裁剪

实测：裁剪成 53 词的段落，音频 12 秒，分低。
换成书里 130~170 词的完整段落，音频 45~55 秒，分明显上去。

现在选段逻辑直接挑 `110 <= 词数 <= 180` 的整段，没有才退回按句拼接。

音色用 `en-US-EmmaNeural`（微软标签带 **Clear**），语速 `-5%`，比默认 Aria 好。

### 4. 删除的 topic_id 在 URL 路径里

```python
# 错：会报 7006「主题不存在」
session.post("/book/topicDel", data={"topic_id": "18428400"})

# 对：
session.get("/book/topicDel/18428400", headers={"X-Display": "json",
            "LOGINUA": "PC", "X-Requested-With": "XMLHttpRequest"})
```

**删除会释放名额。** 朗读限制 3 次（`7054 已超上传次数`），
但删掉一条就能再传一条；报告限制 1 次（`7055 您已经提交过了`），
删掉旧报告也能重新提交。所以低分不是死局，可以删了重做。

### 5. 任务超额仍然计分（但报告不行）

摘抄 10/10 满额后继续提交，平台照收照算分。用 `forceExtra` 控制补录条数。
报告例外：只能有一篇，`tag_5_cnt` 必须为 0 才能提交。

### 6. 讨论帖每条都要有区分度

上游 `generate_topic` 每轮参数完全一样，模型返回几乎相同的内容——
实测 8 条摘抄点评全是同一句 `This sentence is beautiful and meaningful.`（36 词）。

现在 `_variation_hint()` 按序号给不同的切入角度 + 章节切片，
并在提示词里明确禁止那句套话。生成结果 144~190 词，开头互不相同。

### 7. 中文参数走 stdin 变乱码

Windows 下 `sys.stdin` 默认 cp936/GBK，UTF-8 的中文被按 GBK 解成乱码，
`tasks: ["摘抄"]` 会对不上任务名，静默跳过。

修法：`_read_stdin_utf8()` 直接读 `sys.stdin.buffer` 按 UTF-8 解；
插件层 spawn 时固定 `PYTHONUTF8=1` 和 `PYTHONIOENCODING=utf-8`。

### 8. 限流属性名

`api/base.py` 里限流间隔的属性是 `_rate_min_interval`，不是 `default_min_interval`。
写成后者不会报错，但完全不生效，请求会一路狂奔触发平台限流（错误 113）。

### 9. TTS 的 torch 要延迟导入

`api/tts.py` 原来顶部无条件 `import torch` / `qwen_tts` / `soundfile`。
没装 torch 的环境（比如 DSH 运行时）整个模块一导入就崩，
连 edge-tts 都用不了。现在这几个只在 `qwen` 本地后端才导入。

### 10. 超时会被连带杀掉

长任务用后台进程跑（`Start-Process`），别用前台 shell 等——前台超时会把 python 一起杀掉。

## 综合成绩怎么算

老师配置权重，实测一本书是：

```
综合 = 讨论×30% + 朗读×20% + 报告×20% + 摘抄×20% + 阅读进度×10%
```

单项是百分制（`score / 100`，9250 = 92.5 分）。

算提分优先级时看**权重 × 可提升空间**：
讨论权重最高（30%），但满了就 100；朗读和报告各 20%，分数低的时候最值得动。

## 日志

每跑一次落一份到 `python/logs/run-<时间戳>.log`，含 exit code、stdout、stderr。
密码在日志里是 `***`。

## 上游

- 项目：https://github.com/232323523542/haoce
- 许可：MIT（`LICENSE` 随包保留）
- 阅读侧本插件只做了两件事：把 `input()` 交互改成 stdin JSON，把结果包成插件工具

## 说明

模拟阅读上报的是「读过」这个事实，讨论/摘抄/报告的内容由 LLM 生成。
自己对自己负责。

---

# 考试模块

## 一句话原理

用 Python `requests` 直连 `adm.haoce.com` 的考试接口，试卷和答案都是 AES-CBC 密文。
不模拟点击、不跑 App、不需要虚拟摄像头。考场配置里那些检测项（抓拍、截屏告警、
悬浮窗检测）都是 App 客户端本地执行的，走 HTTP 直连时那些代码根本不会跑到。

## 接口链路（都是实测挖出来的）

| 环节 | 接口 | 关键点 |
|---|---|---|
| 鉴权 | `auth.haoce.com/oauth/token` | Basic `kaodehao:kaodehao` + MD5(密码) |
| 考试列表 | `/api/v2/exam/list` | `status=1` 是进行中 |
| 考场详情 | `/api/v2/exam/select/{roomId}` | 用 roomId，不是 paperId；返回 AES 密文 |
| 签承诺 | `/api/v2/userLog/save` | `actionType: promise_accept` |
| 人脸 | `/api/v2/userLog/save` | `actionType: face_compare` + `status: 0` —— 真正让 faceState 变 1 的是这步 |
| 开考 | `/api/v2/exam/start/{roomUserPaperId}` | **必须用 roomUserPaperId**，用 roomId 报 20004 |
| 答题 | `/api/v2/examAnswer/answer` | AES 加密，`content` 传单字母 |
| 交卷 | `/api/examAnswer/submit/{paperId}?submitType=selfSubmit` | 有 `submitMinLimit` 分钟门槛 |

## 五个必踩的坑（改代码前先读）

### 1. AES 加密要注入时间戳
`enc()` 会自动加 `currentTimeMillis`，漏了返回 500 系统异常。
key = `haoce_exam_20231`，iv = `haoce_exam_iv_10`（16 字节，不是 32）。

### 2. 答题字段是 `content` 不是 `contentArray`
单选题 `content: "B"` 才判分。上一版把单字母塞进 `contentArray: ["B"]`，
服务端读 `content` 拿到空串，55 题全判错，0 分。
`contentArray` 只给多选题 `mc` 用。

### 3. 人脸的 `saveOriginalPhoto` 是假成功
`/api/face/saveOriginalPhoto` 回 `code: 0`，但 **faceState 不变**。
真正生效的是 `userLog/save` + `actionType: face_compare` + `status: 0`，
服务端回 `faceCount`/`preCompareAlert`，之后 faceState 才变 1。

### 4. 服务端无条件信任客户端上报
人脸上报的 `status: 0` 服务端直接当比对通过，不校验活体证据、不复核视频。
考场配置里 `simulatorDetection=0`、`hookDetection=0`、`compareAlert=0` 也是关的。

### 5. 单设备登录 + token 缓存
好策单设备在线，每次 `oauth/token` 登录会把手机端踢下线（报 20013「你已在其他终端交卷」）。
所以 `exam_client.py` 把 token 缓存到 `python/exam_session.json`（含明文 token，已 gitignore），
30 分钟内不重复登录；token 被服务端判过期时自动清缓存、重登、重发一次。

## 题库机制：选项乱序怎么应对

平台每次下发试卷选项顺序可能变（`optionShuffle=1`）。所以题库**存选项文本，不存字母**：

```json
{
  "entries": [
    {
      "uuid": "2025112400377",
      "stem": "What happened at a construction site?",
      "answer": "A man was pulled to safety after a building collapse.",
      "options": {"A": "...", "B": "...", "C": "...", "D": "..."}
    }
  ]
}
```

答题时用 `exam_bank.py` 的 `resolve_question()` 在**当前卷子的选项里按文本反查字母**，
相似度门槛 0.90，两个选项分数接近时宁可空着也不猜。

三级兜底：
1. 题库有答案文本 → 文本反查（最可靠）
2. 题库只有字母但存了当时的选项表 → 按旧文本重映射字母
3. 题库只有字母又没选项表 → 标 `low` 置信度，默认跳过（除非 `minConfidence=low`）

仓库自带的 `exam_bank.json` 只有 12 条公开示例题（2018.12 四级第二套听力的公开标准答案，
`source=web_std_201812_cet4_set2`，`verified=false` 表示网上标准答案与平台判定不一致）。
`listening_std.json` 是同样来源的听力答案文本，只作格式示例。
**真实考试题库不入库**：用 `haoce_exam {action:"export"}` 从你自己已交卷的卷子导出，
或按上面格式（`uuid / stem / options / answer`）自行整理。

## 用法

```json
// 1. 列考场
haoce_exam {"action":"list"}

// 2. 看这场的人脸/承诺/交卷门槛
haoce_exam {"action":"select","roomId":"19775"}

// 3. 签承诺 → 过人脸 → 开考
haoce_exam {"action":"promise"}
haoce_exam {"action":"face"}
haoce_exam {"action":"start"}

// 4. 按题库答题（先 dry-run 看匹配计划）
haoce_exam {"action":"answer","dryRun":true}
haoce_exam {"action":"answer"}

// 5. 查进度（已用几分钟、还差几分钟能交、填了几题）
haoce_exam {"action":"status"}

// 6. 交卷 —— 默认拒绝，交卷权归人
haoce_exam {"action":"submit","allowSubmit":true}

// 题库管理
haoce_bank {"action":"show"}
haoce_bank {"action":"check"}                    // 拿交卷的卷子对答案查缺
haoce_bank {"action":"export","outPath":"..."}   // 交卷后反导出题库
```

## 实测成绩（2018.12 四级第二套，710 分制 · 公开示例卷）

这套卷子的公开标准答案与平台判定有偏差（听力 13/25、阅读 29/30），
原因是平台对这套示例卷的答案键做过偏移。真实成绩请自己跑。

## 代码文件

| 文件 | 作用 |
|---|---|
| `python/exam_client.py` | 考试 HTTP 客户端：AES 加解密、token 缓存与自动续期、8 类接口 |
| `python/exam_bank.py` | 题库匹配：文本归一化、选项乱序按文本反查、置信度分级 |
| `python/exam_runner.py` | 9 个动作的 runner：`list/select/promise/location/face/start/answer/status/submit` |
| `python/geo.py` | 坐标系换算（WGS84↔GCJ-02）+ 预设落点（PRESETS，需自己填）+ 定位上报 payload |
| `python/location_rewrite.py` | mitmproxy addon：网络层改写 userLog/save 定位 + AMap regeo 响应 |
| `python/exam_bank.json` | 12 条**公开示例**题库（真实题库不入库） |
| `python/listening_std.json` | 示例卷听力答案文本 |
| `python/exam_session.json` | token 缓存（明文，gitignore，别提交） |
| `lib/index.js` | DSH 工具注册：`haoce_exam` / `haoce_bank` |

## 通用 userLog 上报（action=userlog）

App 的「客户端证据」全部走同一个接口：`POST /api/v2/userLog/save`，
body 是 `{text: AES-CBC(json)}`，json 里 `actionType` 决定上报哪种日志。

| actionType | 含义 | 典型字段 |
|---|---|---|
| `location` | 定位授权 | `content` = 定位对象 JSON 字符串 |
| `promise_accept` | 签诚信承诺 | — |
| `face_compare` | 人脸上报 | `status: 0`、`content` |
| `screen_in` / `screen_out` | 进入/离开考试页 | — |
| `screen_record` | 录屏状态 | `content` |
| `exit_fullscreen` | 退出全屏 | `eventId` |
| `simulator_detection` | 模拟器检测结果 | — |
| `hook_detection` | hook 检测结果 | — |
| `floating_detection` | 悬浮窗检测 | — |
| `illegal_input` | 违规输入 | `quIndex`、`content`、`eventId` |
| `no_operation` | 无操作超时 | — |

用法（插件工具）：

```json
{ "action": "userlog", "roomId": "<ROOM_ID>", "actionType": "screen_in" }
{ "action": "userlog", "roomId": "<ROOM_ID>", "actionType": "face_compare", "status": 0 }
{ "action": "userlog", "roomId": "<ROOM_ID>", "actionType": "location", "content": "{\"latitude\":39.908692,\"longitude\":116.397477}" }
{ "action": "userlog", "roomId": "<ROOM_ID>", "actionType": "custom", "fields": {"eventId": "abc", "status": 0}, "dryRun": true }
```

`fields` 里的键原样进加密 JSON；`content` / `status` 是 `fields.content` / `fields.status` 的简写。
不带 `roomId` 时自动挑进行中的考场；不带 `roomUserPaperId` 时从考场详情里取。
`dryRun=true` 只回显将要上报的 payload，不发请求。

自动补齐（传了就保留）：

- `eventId`：App 用 `createEventId()` 生成，格式 `event-<base36毫秒>-<10位随机>`，约 25 字符
- `outTime`：`screen_in` / `screen_out` 默认补 `1`（秒）

`confirm=true` 时走 `/api/v2/userLog/confirm`（App 里确认一条日志用的接口，报文格式与 save 相同）。

批量上报：

```json
{ "action": "userlog_batch", "roomId": "<ROOM_ID>", "interval": 0.5,
  "items": [
    {"actionType": "screen_in"},
    {"actionType": "face_compare", "status": 0, "content": "ok"},
    {"actionType": "exit_fullscreen", "fields": {"eventId": "my-event"}}
  ] }
```

`items` 里每项支持 `actionType` / `fields` / `content` / `status` / `confirm`；
`eventId` 不传自动生成，返回逐条结果（`total` / `done` / `failed` / `results`）。


## 开考前自检（action=check）

只读，不改任何数据。把考场配置里服务端/客户端会拿来判违规的开关逐条列出来：

```json
{ "action": "check", "roomId": "<ROOM_ID>" }
```

返回字段：

| 字段 | 说明 |
|---|---|
| `faceState` / `promiseState` | 人脸是否已过、诚信承诺是否已签 |
| `location` / `locationStr` / `locationDistance` | 定位校验开关、范围矩形、容差 |
| `campusNetworkLimit` / `campusNetwork` | 校园网校验开关 + 实测结果（调 `campusNetwork/check`） |
| `simulatorDetection` | 模拟器检测（看加速度计方差，5 个窗口里是否全为 0） |
| `hookDetection` | hook 检测 |
| `floatingDetection` | 悬浮窗检测 |
| `screenLock` / `switchScreen` / `capture` | 屏幕固定、切屏检测、人脸抓拍 |
| `deviceLimitState` / `submitMinLimit` / `timeLimit` | 设备限制、交卷门槛、考试时限 |
| `issues` | 汇总的待处理项 |

实测某场期末的考场配置（示意）：
`location=1`（带一段 locationStr 矩形/多边形）、
`floatingDetection=1`、`screenLock=1`、`switchScreen=1`、`capture=1`，
`campusNetworkLimit=0`、`simulatorDetection=0`、`hookDetection=0`、`deviceLimitState=0`。

## 定位注入（action=location）

### 逆向结论

好策 App（`www/app-service.js` 4.3.6）的定位链路：

```
uni.getLocation({type:"wgs84"})            ← 采集口径标称 WGS84
  → GET restapi.amap.com/v3/geocode/regeo  ← 但直接当 GCJ-02 丢进去（没换算）
  → 取 regeo 返回的 POI 坐标（GCJ-02）和地址文本
  → 格式化成 {latitude, longitude, location:"POI名+附近",
             address:"省+市+区+街道+门牌", provName, cityName, countyName,
             adcode, prov, city, county}
  → POST /api/v2/userLog/save
       body = {text: AES-CBC(json)}
       json = {actionType:"location", content:JSON.stringify(定位对象),
               roomId, roomUserPaperId, currentTimeMillis}
```

服务端返回 `code==0` 后，前端才把 `ifSubmitCoordinates=true`，即「定位授权已满足」。
所以注入点就是这个 `content` 字段，和 `face_compare` 走同一个 `userLog/save` 通道。
**上报坐标实际是 GCJ-02**（regeo 返回的 POI 点），不是 WGS84 —— 插件默认 `coord=gcj`。

### 两种注入方式

**1. 直接上报（插件内，推荐）**

```json
{ "action": "location", "preset": "示例点" }
{ "action": "location", "preset": "示例点", "dryRun": true }
{ "action": "location", "lat": 39.907206, "lng": 116.391294, "coord": "wgs" }
```

预设落点在 `python/geo.py` 的 `PRESETS` 里，**默认只有一个示例点**（不是真实考场）。

| 预设 | GCJ-02（上报用） | WGS84 |
|---|---|---|
| 示例点 | 116.397477, 39.908692 | 116.391294, 39.907206 |

要用于真实考场，自己往 `PRESETS` 里加条目：`gcj` / `wgs` 填实测坐标，
`location` / `address` / `provName` / `cityName` / `countyName` / `adcode`
填高德逆地理返回的文本（与坐标成对，别只改一半）。

**2. 网络层改写（App 真机抓包用）**

```bash
set HAOCE_LOC_PRESET=示例点
mitmdump -p 8080 -s python/location_rewrite.py
```

拦两处：`adm.haoce.com/api/v2/userLog/save`（解开 AES → 改 content → 重新加密）、
`restapi.amap.com/v3/geocode/regeo`（换逆地理结果）。
不装 mitmproxy 也能自检链路：`python python/location_rewrite.py --selftest`。

### 注意

- **坐标系**：App 采集是 `wgs84`，地图取点是 `gcj02`，国内两者相差数百米（各地不等），喂错会偏。
- **定位文本要和坐标一致**：只改经纬度不改 `address/location`，服务端若做距离核对会露馅，
  所以 `geo.py` 里坐标和地址是成对给的。
- **不是所有考场都查定位**：只有 `room.config.location` 为 1 且未配 `ipWhiteList` 时前端才要求授权。




## LLM 桥接（答题兜底 / 调用宿主模型）

`lib/index.js` 在 DSH 宿主内注册了一个本地 HTTP 端点，使用宿主自己的 `ctx.llm.stream()`（与 DSH 对话同一套 provider/model，默认模型来自 `agentDefaultModel`）：

```
POST http://127.0.0.1:58837/dsh-haoce/llm
Content-Type: application/json
{"messages":[{"role":"user","content":"..."}], "maxTokens": 2048, "temperature": 0.1}

→ {"ok":true,"text":"..."}
```

- 仅接受回环地址（127.0.0.1 / ::1）的 POST；GET 返回 405。
- 路由以 `auth: 'anonymous'` 注册，但内部仍校验 `socket.remoteAddress` 必须是回环。
- 调用方：`python/exam_runner.py` 的 `_llm_ask()`。做题时题库未命中的题会调它；不可用时该题保持 `no-match` 不写答案。
- 修改 `lib/index.js` 后需要让 DSH 重新加载插件（HMR：改一下 `~/.dsh/profiles/desktop/cordis.patch.yml` 触发 recomposition）。


## 开考时间拦截（v2.3）

服务端对「未到开考时间」的报错：
- `POST /api/v2/exam/start/{roomUserPaperId}` → `20000 未开始，不允许进入考场`
- `POST /api/v2/examAnswer/answer` → `20004 考生试卷信息错误`

`exam_runner.py` 现在在 `start`/`answer`（非 dryRun）/`status` 前先看考场 `info.startTime/endTime`：
- 未到时间 → 返回 `{ok:false, blocked:true, code:'EXAM_NOT_STARTED', countdown:'X 小时 Y 分后开考'}`，不调服务端；
- 已结束 → `EXAM_ENDED`；
- 答题途中遇到 20004 → 停止并返回 `PAPER_INFO_ERROR`（已写入的保留）；
- `status` 未开考时返回 `phase:'before', examStarted:false, countdown:...`，不再去调 exam_start 撞 20000；
- 强制跳过拦截传 `force:true`。

GUI：流程结果把 `blocked` 显示为「已拦截」+ 黄色；守护在未开考阶段只打一行倒计时（变化时才打），不再刷人脸/定位。
