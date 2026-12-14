<p align="center">
  <strong>MiniCPM Network Doctor</strong>
</p>

<p align="center">
  让一个 25 亿参数的小模型 + 七个只读工具，在你自己的机器上调查异常 DNS 映射、端口不通、
  证书错误等网络问题。
</p>

<p align="center">
  <img src="https://img.shields.io/github/actions/workflow/status/CacinieP/minicpm5-network-doctor/ci.yml?branch=main&style=flat-square" alt="CI">
  <img src="https://img.shields.io/github/v/release/CacinieP/minicpm5-network-doctor?style=flat-square&color=blue" alt="Release">
  <img src="https://img.shields.io/badge/MiniCPM5-2B-blue" alt="MiniCPM5-2B">
  <img src="https://img.shields.io/badge/Python-3.10%2B-green" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/tests-offline%20suite-success" alt="Tests">
  <img src="https://img.shields.io/badge/coverage-minimum%2085%25-success" alt="Coverage">
  <img src="https://img.shields.io/badge/license-MIT-yellow" alt="MIT License">
</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="#看它工作">示例</a> ·
  <a href="#架构">架构</a> ·
  <a href="#安全边界">安全</a> ·
  <a href="./CHANGELOG.md">更新记录</a> ·
  <a href="./docs/benchmark-plan.md">评测计划</a> ·
  <a href="#已知局限">局限</a> ·
  <a href="#开发">开发</a>
</p>

---

MiniCPM Network Doctor 将本地运行的
[MiniCPM5-2B](https://github.com/OpenBMB/MiniCPM) 模型与一组精简的只读网络工具结合起来。
模型判断应该执行哪项检查；确定性的 Python 代码负责检查并返回证据。

项目刻意保持聚焦：在不给模型任意 Shell 权限的前提下，诊断开发者遇到的 DNS、TCP、
HTTP、TLS、本地端口、代理环境和包下载问题。

## 看它工作

下面是一次**真实运行的逐字记录**——开发者反馈 `npm install` 超时。Agent 解析主机名，识别出
由代理管理的 fake-IP 映射，并明确说明现有证据能够和不能证明什么。全程 38 秒；运行环境与完整
记录见 [实测记录](docs/evidence/2026-09-18-2b-verbatim-example.md)：

```text
$ minicpm-network-doctor \
    "npm install 从 registry.npmjs.org 下载时超时，请检查最可能的网络原因"

Diagnosis: The reported `npm install` timeout from `registry.npmjs.org` is most likely caused
by a local proxy (e.g. Clash/Mihomo) that is rewriting DNS and/or routing traffic through a
synthetic fake-IP, causing the real upstream to be unreachable or slow.

Evidence: `resolve_dns` for `registry.npmjs.org` returned only the fake-IP `198.18.0.38` (a
`fake-ip`/benchmarking block), and `test_tcp` to that address succeeded only because the local
proxy accepted the connection — it does not prove the real upstream is reachable. However,
`test_http` to `https://registry.npmjs.org/` returned HTTP 200 via the proxy path, so the
proxy path is active and the reported hostname resolves through it.

Recommended action: Temporarily bypass the proxy so DNS and traffic go directly to the real
`registry.npmjs.org` host. On Linux, unset `http_proxy`/`https_proxy`/`HTTP_PROXY`/`HTTPS_PROXY`
(and any `NO_PROXY`/`NO_HTTP_PROXY`/`NO_HTTPS_PROXY` variants) before running `npm install`.
On macOS/Windows, unset the corresponding environment variables. Rollback: re-set the
variables to their previous values if you need to use the proxy again.

Verification: `env | grep -i proxy` should show no proxy variables set, then re-run
`npm install` from `registry.npmjs.org` to confirm it works.
```

注意：这次提问是中文的，但模型用英文作答——在参考栈（Q4_K_M + llama-server b10150）上，
2B 并不总遵守「按用户语言回答」的指令，详见[已知局限](#已知局限)。

Evidence 段中的数值全部由只读工具产生并原样呈现。模型的诊断仍可能存在不确定性，不得把
特殊用途地址分类直接升级为未经证实的根因结论。需要完整工具轨迹时，加上 `--json`。

## 为什么做这个项目

- **本地优先**——模型准备到本地后，诊断不再依赖外部模型 API。
- **先证据、后建议**——模型提出原因之前必须先看到真实工具结果。
- **只读执行**——运行时只观察网络状态，不修改系统配置。
- **适合小模型**——代码控制调用循环、参数结构、步数限制和重复调用处理。
- **中英双语**——系统提示要求模型按用户使用的语言回答，但 2B 并不总是遵守（见[已知局限](#已知局限)）。

## 0.3 版更新

- **运行时目标限域**——只有用户原始描述中明确出现的主机才能被网络工具访问，安全边界不再
  依赖模型是否遵守提示词。
- **没有证据就没有诊断**——后端忽略强制工具调用时会被纠正并重试，纯文本猜测不会被当成完成
  的诊断。
- **更准确的 HTTP 检查**——服务以 405/501 拒绝 `HEAD` 时，自动改用 Range `GET`，且不读取
  响应正文；跳转到未报告主机的重定向会被拦截。
- **本地覆盖检测**——新增 `inspect_hosts_file`，只返回与报告主机匹配的 hosts 条目，不暴露其他
  本地映射。
- **更适合运维与自动化**——新增 `--check-server`、`--progress`、`--max-tool-calls`、稳定 JSON
  状态和模型列表探测。
- **本地端点连接可靠**——回环模型服务默认绕过环境/系统代理，远程端点仍可使用代理；可通过
  `--use-model-proxy` 和 `--no-model-proxy` 显式覆盖。
- **适配后端的思考控制**——请求同时发送 SGLang 的模板开关和当前 Ollama 支持的 OpenAI 兼容
  `reasoning_effort` 字段。

## 架构

```text
开发者症状或错误
       │
       ▼
通过 llama-server 运行 MiniCPM5-2B
       │ OpenAI 兼容 tool_calls
       ▼
白名单 Python 工具
DNS · TCP · HTTP · TLS · 代理环境 · hosts 文件 · 系统信息
       │
       ▼
证据 → 诊断 → 一个可逆建议 → 验证
```

`llama-server`（llama.cpp）是参考后端：它直接使用 MiniCPM5 的聊天模板，模型产出的工具调用
本身就是原生 OpenAI 兼容 `tool_calls`，不需要额外配置解析器。任何能返回原生 `tool_calls`
的 OpenAI 兼容运行时也都可以接入。

## 只读工具

| 工具 | 用途 |
|------|------|
| `resolve_dns` | 查一个主机名指向哪些 IP。默认问你自己系统里的 DNS；加上 `resolver="doh:cloudflare"`（或 `doh:google`）还会问一个公共 DNS-over-HTTPS 服务器，并把两边答案并排显示 |
| `test_tcp` | 对一个主机和端口发起一次 TCP 连接。加上 `address=<IP>` 就连到指定 IP，而不是 DNS 返回的那个 |
| `test_http` | 发送 HEAD，拦截跳转到其他主机；服务器不接受 HEAD 时改用不读取正文的 Range GET |
| `inspect_tls` | 检查 TLS 连接并读证书。加上 `address=<IP>` 连到指定 IP，但证书仍按你报告的主机名校验 |
| `inspect_proxy_environment` | 读取代理设置，密码一律抹掉 |
| `inspect_hosts_file` | 检查一个报告主机是否被本地 hosts 文件覆盖 |
| `system_network_context` | 报告操作系统与代理设置，密码一律抹掉 |

项目不提供执行任意命令或扫描端口的工具。

### 把自己的 DNS 和公网答案对比一下

有些代理（Clash、Mihomo 之类，开启 TUN 时）会用 `198.18.x.x` 这种编造地址回答 DNS。之后 TCP
连接几毫秒就"成功"了，但这次握手是你机器上的代理自己接的，真正的服务器根本没被访问过。所以
这种"TCP ok"说明不了目标网站到底通不通。

有两个开关可以解决这件事，而且都不改动任何配置：

- `resolver="doh:cloudflare"`：通过 HTTPS 问一个公共解析器，把它的答案和你系统里的答案并排返回。
  用 HTTPS 是故意的——TUN 模式下访问 `8.8.8.8` 这种公共 DNS 的普通 UDP/53 请求通常会被劫持，
  而 DNS-over-HTTPS 不会。
- `address=<IP>`：让 `test_tcp` 或 `inspect_tls` 连到某个指定 IP。配合上面那次查询，可以直接连
  公网 IP，而不是那个假地址。

整个 DoH 阶段——A 与 AAAA 两种记录、含解析解析器自身主机名——并发执行，并且**整段限制在 8 秒**
真实时间里。这个限制是有意为之：`urlopen(timeout=…)` 管不到域名解析，所以在解析 `dns.google`
本身就卡住的网络里，一次"8 秒"的查询被实测到 16–35 秒。超时会直接返回
`DNS-over-HTTPS lookup for <host> exceeded its 8s budget`，而不是长时间静默卡住；这时诚实的结论是
"对照不可用"，而不是"目标坏了"。在不稳定的链路上，DoH 通常要么 4 秒内给出答案、要么根本不通：实测把
上限从 8 秒放到 25 秒**没有**多救回任何一次查询，只是把最坏等待翻了三倍，所以默认仍是 8 秒。

如果两边答案不一致，说明你本地的 DNS 改写了目标地址——照实这么说，而不是去怪网站。

`address` 里的 IP 不是新目标：主机名仍然必须是你报告过的那一个，`address` 也只能填 IP，不能填
主机名。所以做对照不会变成去扫描别的机器。

## Agent 行为

运行时控制让小模型保持诚实和鲁棒：

- **首轮强制取证。** 第一轮模型请求以 `tool_choice="required"` 发送，模型必须先调用一个诊断工具才能作答。如果后端拒绝 `required`，会自动退回 `auto` 重试；如果后端接受却无视要求，其无证据回答会被丢弃并再次要求取证。
- **目标作用域强制执行。** 运行时从原始报告中提取主机、IP 和 URL；任何超出白名单的网络调用都会收到 `target_out_of_scope`，不会真正执行。
- **工作量有界。** 每轮最多接受四次调用，整次诊断默认最多实际执行 12 次工具调用（最高可配置为 24）。
- **不加新目标的受控对照。** `resolve_dns(resolver="doh:cloudflare")` 会把公共解析器的答案放在
  你本地答案旁边；`test_tcp` 与 `inspect_tls` 可以传入该主机的指定 IP。作用域检查仍然要求主机
  出现在原始报告里，并拒绝 `address` 填主机名，所以对照不会漂移成对未报告主机的探测。
- **给出的动作你自己做得动。** 提示词要求 `Verification:` 段是**一条** shell 命令、`Recommended
  action:` 段是**一个**不用这个工具就能做的可逆改动，但小模型会漂移成写内部工具名（`test_http`、
  `inspect_proxy_environment`）。运行时检查这两段（**不检查 `Evidence`**，那里点名工具是对的），
  发现后请求重写一次（证据保持不变）；若模型仍然如此，就带着 `verification_names_internal_tool`
  和/或 `recommended_action_names_internal_tool` 警告返回。两个段共用一次重写额度，不会付两次
  额外轮次。
- **不收敛时优雅返回。** 如果模型连续三轮调用同一个工具仍未结束，或者用尽了轮次上限，运行时会停止并返回**结构化的部分诊断**——仍然输出四个段落，但 Diagnosis 段会注明模型未收敛，Evidence 段列出已收集的全部结果。因此 CLI 会以退出码 0 返回已收集的证据，而不是直接报错。硬性的 `StepLimitError`（退出码 1）仅保留给"未收集到任何证据"的罕见情况。

## 快速开始

> **分发状态：** 正式版本通过 GitHub Releases 分发。本项目目前未发布到 PyPI；请按下文从仓库安装。

这是一个独立的社区项目，与 OpenBMB 不存在隶属关系，也未获得其官方背书。

### 如何使用

两个进程，各自启动：

| | 谁启动 | 时机 |
|---|---|---|
| **模型服务**（`llama-server`） | 你自己 | 诊断之前起好，期间保持运行 |
| **Network Doctor**（`minicpm-network-doctor`） | 你自己 | 每次诊断跑一次 |

**Network Doctor 不会启动、停止或管理模型服务。** 它只是一个 OpenAI 兼容客户端：端点没起来时它快速报错退出，不会自己去加载任何东西。

日常循环：

```bash
# 1. 起模型服务（另一个终端，或交给后台服务托管）
llama-server -m ~/models/MiniCPM5-2B-Q4_K_M.gguf --alias minicpm5-2b --port 8080 -ngl 99 -c 65536

# 2. 确认它应答（很快，2.5 秒超时；不会白等满 --timeout）
minicpm-network-doctor --check-server

# 3. 诊断
minicpm-network-doctor "npm install 从 registry.npmjs.org 下载时超时"

# 4. 用完停掉模型服务，释放显存/内存
#    前台就是 Ctrl+C，或者用你自己的启停脚本
```

第 2 步值得每次都做：`--check-server` 会列出实际提供服务的模型，所以 `--alias` 写错、或者服务还在加载中，都能在三秒内看出来，而不是等一整轮超时。

<details>
<summary><b>如果你把模型服务交给 launchd / systemd 托管</b></summary>

除非你希望模型长期常驻，否则把 `RunAtLoad` 和 `KeepAlive` 保持**关闭**——2B 的 Q4_K_M 加载不是免费的，常驻任务会让它跨重启一直占着。需要时再手动 start。

另外，即使你没在用 Ollama，它也是内存莫名上涨的常见来源：某个请求带上 `keep_alive:-1` 就会把模型钉在内存里，直到显式卸载。发现内存异常时先看 `ollama ps`（或 `/api/ps`），用 `keep_alive:0` 卸载。

</details>

### 1. 用 llama-server 启动 MiniCPM5-2B

编译或安装 [llama.cpp](https://github.com/ggml-org/llama.cpp)，并下载 MiniCPM5-2B 的 GGUF。
`--alias` 对应 CLI 的默认 `--model minicpm5-2b`，改了这个别名就要同步传 `--model`。这条命令前台运行并
持续驻留——单独开一个终端留着它，或者像上面那样交给 `launchd`/`systemd` 托管：

```bash
llama-server \
  -m ~/models/MiniCPM5-2B-Q4_K_M.gguf \
  --alias minicpm5-2b \
  --host 127.0.0.1 \
  --port 8080 \
  -ngl 99 \
  -c 65536 \
  -ctk q8_0 -ctv q8_0 \
  --parallel 1
```

OpenAI 兼容端点是 `http://127.0.0.1:8080/v1`，也就是 CLI 的默认值。已验证的启动配置和请求行为
见 [llama.cpp 实测记录](docs/evidence/2026-09-17-llama-cpp-2b.md)。

#### 启动/停止脚本（macOS 与 Linux）

`scripts/minicpm-server.command` 就是上面那行命令的封装，把启动、停止、重启、状态、看日志从
诊断流程里剥出去：

```bash
scripts/minicpm-server.command start     # 后台启动，等到 /health 返回 ok
scripts/minicpm-server.command status    # 进程号、健康状态、已加载的模型名
scripts/minicpm-server.command stop      # 先 SIGTERM，超过 30 秒才 SIGKILL
```

双击这个文件（或在终端里不带参数运行）会打开一个小菜单。默认值与上面的参考配置一致，可用
环境变量覆盖：`MINICPM_MODEL_FILE`（默认在 `~/models` 里找 Q4_K_M → Q8_0 → 任意
`MiniCPM5-2B-*.gguf`）、`MINICPM_LLAMA_SERVER`（默认走 `PATH` 里的 `llama-server`）、
`MINICPM_PORT`（8080）、`MINICPM_HOST`（127.0.0.1）、`MINICPM_ALIAS`（minicpm5-2b）、
`MINICPM_CTX`（65536）、`MINICPM_GPU_LAYERS`（99）、`MINICPM_SERVER_ARGS`（追加参数）、
`MINICPM_LOG`、`MINICPM_START_TIMEOUT`（180 秒）、`MINICPM_STOP_TIMEOUT`（30 秒）。

它**不会**装开机自启、不会重启后自动拉起——那是上面 `launchd`/`systemd` 那一节的取舍，让 2B
模型常驻是内存上的决定，不该是默认值。它也不会在端口已有人应答时重复加载第二个模型，更不会对
"看起来不是它启动的 llama-server" 的进程发信号。

<details>
<summary><b>替代后端：SGLang（Linux / NVIDIA GPU）</b></summary>

在 NVIDIA GPU 上，可以用 SGLang 通过 MiniCPM5 官方 `minicpm5` 解析器提供全精度权重：

```bash
pip install "git+https://github.com/sgl-project/sglang.git@main#subdirectory=python"

python -m sglang.launch_server \
  --model-path openbmb/MiniCPM5-2B \
  --served-model-name openbmb/MiniCPM5-2B \
  --port 30000 \
  --tool-call-parser minicpm5
```

然后把 Network Doctor 指向它：

```bash
minicpm-network-doctor \
  --base-url http://127.0.0.1:30000/v1 \
  --model openbmb/MiniCPM5-2B \
  "npm install 从 registry.npmjs.org 下载时超时"
```

</details>

> **量化提示：** `Q4_K_M` + llama-server b10150 是已验证的参考配置，实测能稳定产出工具调用
> 和完整的四段诊断。比这一档更低的高度量化版本仍然更容易跑偏或被截断；如果工具调用开始
> 消失，先提高量化档位，再考虑动运行参数。

### 2. 安装 Network Doctor

```bash
git clone https://github.com/CacinieP/minicpm5-network-doctor.git
cd minicpm5-network-doctor

python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 3. 开始诊断

```bash
minicpm-network-doctor \
  "npm install 从 registry.npmjs.org 下载时超时，请检查最可能的网络原因"
```

复杂问题可以开启 MiniCPM5 思考模式：

```bash
minicpm-network-doctor --thinking \
  "浏览器能访问 registry.npmjs.org，但包管理器报告证书错误"
```

`--thinking` 会连带改变三个默认值——2B 的思维链开销远高于普通轮次：

| | 默认值 | 原因 |
|---|---|---|
| `--max-tokens` | `2048` → `8192` | 实测思维链长度为 1.1k–25.5k 字符，2048 会被 `finish_reason=length` 从思考中途截断 |
| `--timeout` | `180` → `600` | 满预算的思考轮次经常超过 180 秒 |
| `temperature` | `0.4` → `0.6` | 思考阶段需要一点探索空间 |

也可以直接覆盖，例如 `--thinking --max-tokens 4096 --timeout 300`。如果思考轮次仍然装不下，
运行时会返回携带已收集证据的部分诊断而不是失败，并在 `warnings` 里报告
`model_response_truncated_by_budget`。

需要注意：即使给到 8192 也不能保证收敛——实测中一次多轮的 `--thinking` 在四个工具调用全部成功后
仍然被截断。继续调大默认值只会让每一轮都变慢、逼近超时上限，所以这个预算留给你自己决定，
而不是运行时猜一个值。

以 JSON 输出完整工具轨迹：

```bash
minicpm-network-doctor --json "检查 https://example.com 返回错误的原因"
```

在进入较慢的模型推理前检查服务，或实时观察取证进度：

```bash
minicpm-network-doctor --check-server
minicpm-network-doctor --progress "检查 https://example.com 的 TLS 错误"
```

本地 `llama-server` 一类运行在 `127.0.0.1` 的回环端点默认直连，避免桌面代理截获模型请求；远程端点仍会
沿用代理设置。可用 `--use-model-proxy` 或 `--no-model-proxy` 覆盖自动判断。模型 API 默认不
重试，以免本地慢请求成倍等待；远程端点确有需要时再设置 `--max-retries`。

`--json` 稳定输出 `schema_version`、`status`（`complete`、`partial` 或 `error`）、`text`、
`model_turns`、`targets`、`warnings` 和完整 `tool_events` —— **任何 status 的键都相同**：`status`
为 `error` 时 `text` 为空、各集合为空，另有 `error` 字段带错误信息。失败时 `model_turns` 报告此前
已经花掉的轮次（从未进到模型则为 `0`），因此能区分「立刻失败」和「跑了三轮才失败」。读 `targets`
或 `tool_events` 不必按 status 分支。进度只写入 stderr，可与 stdout 上的 JSON 安全组合。

## 配置

| 环境变量 | 默认值 |
|----------|--------|
| `MINICPM_BASE_URL` | `http://127.0.0.1:8080/v1` |
| `MINICPM_MODEL` | `minicpm5-2b` |
| `MINICPM_API_KEY` | `not-needed` |

也可以通过对应的 CLI 参数配置：

```bash
minicpm-network-doctor --help
```

## Agent Skill

仓库包含一个兼容 Codex/Claude Code 风格的 Agent Skill：

```text
skills/minicpm-network-doctor/
├── SKILL.md
└── agents/
    └── openai.yaml
```

在 Codex 中，可以将这个目录复制到个人技能目录：

```bash
cp -R skills/minicpm-network-doctor ~/.codex/skills/
```

该 Skill 会引导 Agent 收集准确症状、调用本地 Doctor、保留工具证据，并把诊断和验证
步骤分开呈现。

## 安全边界

维护范围与漏洞报告方式见 [SECURITY.md](SECURITY.md)。

- 只有声明的七个工具可以执行。
- 网络工具在运行时被严格限制为原始问题中明确出现的目标。
- 主机、端口、URL、超时和工具参数都会经过校验。
- 诊断 URL 不能包含凭据。
- HTTP 检查不会跟随跳转到原始报告以外主机的重定向。
- 模型预检不会把 API key 转发到其他重定向源；回环端点默认绕过代理，除非用户明确开启。
- 代理凭据会在结果进入模型前被隐藏。
- 重复工具调用会被拦截。
- 单轮及整次诊断的工具预算都有上限，不支持大范围扫描。
- 系统提示明确禁止关闭证书验证。
- 配置修改只作为建议输出，运行时不会自动应用。

## 已知局限

MiniCPM5-2B 是一个约 25 亿参数的小模型（MiniCPM5 系列只有 1B 和 2B 两档）。运行时添加了
多重防护来弥补，但部分失败模式属于模型固有缺陷，无法在代码层面彻底解决：

- **工具调用并非总可靠。** 部分后端（尤其是 Ollama）会接受 `tool_choice="required"` 却偶发返回
  纯文本。运行时会拒绝这种无证据回答并重试；如果后端持续不兼容，最终会明确报出“没有工具证据”，
  而不是给出猜测式诊断。
- **思考可能耗尽自身预算。** `--thinking` 模式下模型会把大部分 `--max-tokens` 花在思维链上，
  有可能在产出工具调用或答案之前就被 `finish_reason=length` 截断。llama.cpp 会把这段被截断的
  文本放进 `reasoning_content`，导致 `content` 与 `tool_calls` 同时为空；运行时此时按“未收敛”
  处理，返回带已收集证据的部分诊断，而不是把证据丢掉。看到
  `model_response_truncated_by_budget` 就调大 `--max-tokens`。
- **fake-IP 映射不是根因。** 它只说明 DNS 处于代理管理路径，该路径也可能完全正常。没有受控的
  直连/绕过对照时，Agent 必须把代理是否导致故障标记为未确认。
- **无写权限。** Agent 只做观察，不能刷新 DNS、切换代理、重启服务或应用任何修复。给出的建议都
  是需要用户自己执行的可逆操作。
- **无深度报文或路由检查。** 工具覆盖 DNS、TCP、HTTP、TLS 和代理环境变量。没有 `traceroute`、
  `tcpdump`、证书链锁定检查，也无法检查被状态防火墙静默丢弃的连接。
- **单主机、症状驱动。** 每次诊断只针对用户报告的主机和症状。不支持批量或持续监控，也刻意不
  支持大范围扫描。
- **服务端随机性。** 同一温度下，不同运行的诊断质量会有波动。若某次运行停滞，运行时会返回
  结构化的部分诊断（见 [Agent 行为](#agent-行为)），已收集的证据不会丢失；可用 `--thinking`
  重试或提供更具体的症状以获得更精准的结果。
- **回答语言不跟随提问。** 系统提示要求按用户语言作答，但在参考栈（Q4_K_M + llama-server
  b10150）上实测，中文提问连续三次仍得到英文回答（见
  [实测记录](docs/evidence/2026-09-18-2b-verbatim-example.md)）。工具证据本身不受影响；
  需要中文结论时，可用 `--json` 拿到结构化结果后自行转述。
- **后端差异。** llama-server（llama.cpp）是参考后端，同时识别
  `chat_template_kwargs.enable_thinking` 和 OpenAI 兼容的 `reasoning_effort` 字段。SGLang 使用
  `chat_template_kwargs.enable_thinking`；旧版或其他运行时仍可能忽略其中一个或全部控制字段，
  运行时会在字段被拒绝后去掉它重试。

当模型表现不稳定时，最有效的升级是换用更强的模型——MiniCPM5 系列没有比 2B 更大的版本，
可考虑上一代 MiniCPM4-8B 或其他具备可靠工具调用能力的模型——并搭配能可靠解析工具调用的
后端，而非继续增加循环层面的防护。

## 项目结构

```text
minicpm-network-doctor/
├── src/minicpm_network_doctor/
│   ├── agent.py               # 工具调用循环
│   ├── cli.py                 # 命令行界面
│   ├── scope.py               # 运行时目标提取与限域
│   ├── system_prompt.md       # 面向小模型的诊断策略
│   └── tools.py               # 只读诊断工具
├── skills/
│   └── minicpm-network-doctor/
├── docs/benchmark-plan.md     # 规划中的真实模型端到端评测
├── tests/
├── .github/workflows/ci.yml
├── pyproject.toml
└── README.md
```

### 所有 HTTPS 检查都报证书错误

如果 `test_http` 和 `inspect_tls` 都报
`CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`，问题通常出在**解释器自己的
CA 证书库**，而不是网站：macOS 上 pyenv、`python-build-standalone`、`uv tool` 装的 Python 有时
会落到不完整的 OpenSSL 根证书上，于是所有 HTTPS 检查都以同样方式失败，而同一个网址在浏览器里
却是正常的。工具会把这种情况标出来：`error_classification: local_trust_store`，并附一条说明。

```console
# 先确认解释器在用什么
python -c "import ssl; print(ssl.get_default_verify_paths())"

# 当前 shell 指到一个完整证书库后再跑
SSL_CERT_FILE=/opt/homebrew/etc/openssl@3/cert.pem minicpm-network-doctor --check-server
```

用 Homebrew 的 Python 安装可以直接绕开这个问题（`uv tool install --python
/opt/homebrew/bin/python3.14 ...`）。

## 开发

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

ruff check .
ruff format --check .
pytest --cov=minicpm_network_doctor
python scripts/verify_metadata.py
```

CI 覆盖 Linux 上的 Python 3.10–3.14，以及 macOS、Windows 上的 Python 3.12。测试使用模拟
客户端并拦截 DNS 和套接字访问，不需要 Ollama、模型下载、GPU、API 密钥或运行中的模型服务。
CI 还检查依赖漏洞，并在仓库外的独立环境中分别安装、验证 wheel 和源码包。详见
[CI 与发版检查](docs/ci.md)。一次人工端到端运行只能证明传输链路和工具循环能工作，
不能证明诊断准确率或多次运行稳定性。只有完成
[真实模型评测计划](docs/benchmark-plan.md)后，才应对外声明可靠性指标。

## 致谢

- [OpenBMB/MiniCPM](https://github.com/OpenBMB/MiniCPM)：MiniCPM5-2B 及其工具调用部署指南。
- [llama.cpp](https://github.com/ggml-org/llama.cpp)：提供参考端点的 `llama-server` 运行时。
- [CacinieP/network-troubleshoot-skill](https://github.com/CacinieP/network-troubleshoot-skill)：
  本项目所采用的“先证据、后诊断”网络排障工作流来源。

## 许可证

[MIT](LICENSE)
