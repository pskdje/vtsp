# vtsp — VTube Studio 插件

> [!IMPORTANT]
> 本项目所有代码均由 AI 编写，非人类编写。

控制 Live2D 模型行动的 VTube Studio 插件（基于 coovts），并提供 MCP 服务端（基于 zeromcp）供 AI 控制。插件本体与 MCP 服务端同属一个进程：提供 `--mcp-port` 时在同一进程内启动 MCP 服务端，未提供时仅使用插件本体。

## 目录结构

```
├── vtsp\          # 包源码
├── samples\       # 演示样例（行动编排数据、脚本、插件）
├── tests\         # unittest 测试
├── docs\          # 接口文档（上下文环境、子进程通信）
├── planning\      # 编写资料（详见 planning/README.md）
├── pyproject.toml # 包元数据
├── LICENSE        # 开源协议
└── README.md      # 自述文件
```

## 功能特性

- **插件本体**：coovts 连接 VTS，实时读取/快照/设置/归还 Live2D 追踪参数（≥1Hz 重发保持）
- **行动编排**：静态 JSON 数据（多文件加载、结束后调用行动/表情/动画）+ 行动编排脚本（Python 模块或子进程）；关键帧支持 easing 过渡（行动/轨道/关键帧三级缺省），手动设置支持指定时长过渡到目标值
- **随机参数生成**：内置插件，支持完全随机、加权随机、随机开关、随机正态分布
- **表情 / 动画**：模型可用列表获取（去扩展名）与调用；动画经模型热键触发
- **插件系统**：可热加载的"插件的插件"（Python 模块或子进程），卸载时完全清除
- **子进程**：跨语言（不限于 Python）脚本/插件的运行形式，JSON-RPC 线协议
- **MCP 服务端**：zeromcp HTTP 传输，9 个工具 + 2 个资源
- **统一日志**：全程序单例，控制台 + 文件双路输出
- **UI**：纯日志输出 / 交互式 ANSI 终端 GUI / Tkinter GUI ；UI 名单与创建统一经 `vtsp.ui` 执行

## 环境要求与依赖

- Python ≥ 3.14（开发环境 3.15）
- 运行依赖：`coovts>=0.1.0`、`websockets>=17.1`、`pydantic>=2.13.5`、`zeromcp>=1.10.3`

## 安装

在项目根下直接运行（当前目录在 `sys.path` 中，无需安装）：

```shell
python.exe -m vtsp --help
```

如需任意目录可导入，可选规范化安装：

```shell
pip install -e .
```

## 快速开始

```shell
# 纯插件模式：连接 VTS（ws://localhost:8001），控制 Live2D 模型
python -m vtsp

# 启动 MCP 服务端（HTTP，默认 127.0.0.1，可 --mcp-host 指定地址）
python -m vtsp --mcp-port 8765

# 加载静态行动、注册脚本、加载插件，并写日志文件
python -m vtsp -a samples/actions/demo.json -s samples/scripts/demo_script.py -p samples/plugins/demo_plugin.py -l

# 终端 GUI
python -m vtsp --ui gui

# Tkinter GUI （支持亮/暗主题）
python -m vtsp --ui tk
```

首次启动会在工作目录创建默认 `config.json`（可用 `-c` 指定路径）。VTS 认证 token 为空时 VTS 弹窗授权，获取后自动回写配置文件（明文）。

## 命令行参数

| 选项 | 说明 |
| ---- | ---- |
| `-vh HOST` / `--vts-host HOST` | VTS WebSocket 主机，默认值 `localhost` |
| `-vp PORT` / `--vts-port PORT` | VTS WebSocket 端口，默认值 `8001` |
| `-mp PORT` / `--mcp-port PORT` | MCP 服务端端口号，提供才启动 MCP 服务端 |
| `-mh HOST` / `--mcp-host HOST` | MCP 服务端监听地址，默认值 `127.0.0.1` |
| `-c PATH` / `--config PATH` | 配置文件路径，默认工作目录 config.json |
| `-a FILE ...` / `--actions FILE ...` | 启动时加载的静态编排数据文件（可多次） |
| `-s FILE ...` / `--script FILE ...` | 注册的行动编排脚本文件（可多次） |
| `-p PATH ...` / `--plugin PATH ...` | 启动时加载的插件路径（可多次） |
| `--ui {log,gui,tk}` | 界面类型，默认值 `log` |
| `-l [PATH]` / `--log [PATH]` | 写日志文件；PATH 缺省为工作目录 vtsp.log |
| `-ll LEVEL` / `--ui-log-level LEVEL` | UI 中日志显示等级 `debug` / `info` / `warning` / `error` ，默认值 `info` |
| `-rs SEC` / `--resend-interval SEC` | 参数重发周期（秒），默认值 `0.1` （满足 VTS ≥1Hz 要求） |
| `-fs` / `--force-subprocess` | .py 脚本/插件强制走子进程形式 |
| `--deny-request-shutdown` | 禁止上下文请求退出（默认允许） |
| `-h` / `--help` | 帮助 |

参数错误/端口占用 → stderr 报错非零退出；Ctrl+C 干净卸载。

## 配置

`config.json`（`-c` 覆盖；优先级：默认 < config < CLI）：

```jsonc
{
	"token": "",                    // VTS 认证 token（明文）
	"plugin": { "name": "vtsp", "developer": "DeepSeek" },   // VTS 插件信息
	"vts": { "host": "localhost", "port": 8001 },   // VTS 连接信息
	"mcp": { "host": "127.0.0.1", "port": 0 },   // MCP 服务端配置  port<=0 不启动
	"actions": [],                  // 启动时加载的静态编排数据文件
	"scripts": [],                  // 注册的行动编排脚本文件
	"plugins": [],                  // 启动时加载的插件路径
	"interpreters": { ".js": "node", ".lua": "lua" },   // 扩展名→解释器（子进程用）
	"log": "",                      // 日志文件路径；空 = 不写文件
	"resend_interval": 0.1,         // 重发周期（秒），满足 ≥1Hz
	"ui": "log",                    // 要使用的 UI ，可用 log | gui | tk
	"ui_log_level": "info",         // UI 中日志显示等级
	"force_subprocess": false,      // 强制 .py 脚本/插件走子进程形式
	"allow_request_shutdown": true  // 允许上下文（插件）请求退出；false 拒绝
}
```

## 架构概述

- **插件本体**（`vtsp.core.PluginCore`）：生命周期装配根。按序装配内置插件 → 静态行动 → 行动编排脚本 → VTSClient（连接/认证/事件订阅）→ 其余插件 → MCP → UI；终止逆序。
- **上下文环境**（`vtsp.context.Context`）：插件访问完整上下文；行动编排脚本经中间层 `ScriptContext` 有限访问。详见 [docs/context.md](docs/context.md)。
- **控制器**（`vtsp.controller.Controller`）：线程 → 事件循环安全桥。MCP 与插件本体分线程运行，跨线程读写经 Controller 提交或锁保护状态视图（按无 GIL 显式同步）。
- **子进程**（`vtsp.subprocess`）：脚本/插件的跨语言运行形式，JSON-RPC 线协议。详见 [docs/subprocess.md](docs/subprocess.md)。

```
VTS (WebSocket) ── vtsp ──┬── 插件本体（上下文/行动/脚本/插件/子进程/UI）
                          └── MCP 服务端（HTTP，--mcp-port 时启动）── AI
```

## MCP

仅 HTTP 传输（streamable HTTP `/mcp` 与 SSE `/sse`），未提供 `--mcp-port` 或对应配置时不启动。

### 资源与文件映射说明

| 资源 | URI | 说明 |
| ---- | --- | ---- |
| 默认参数信息及用途 | `vts://parameters` | 包内 `resources/parameters.json` |
| 行动编排编写指导 | `vts://actions_schema` | 包内 `resources/actions.schema.json` |

## 行动编排

- **静态编排数据**：JSON 文件，格式见 [actions.schema.json](vtsp/resources/actions.schema.json)（多文件加载、后加载覆盖；行动结束后可调用其他行动/表情/动画；`easing` 分行动/轨道/关键帧三级缺省（范围广的被更窄的覆盖），支持线性/慢进快出/快进慢出/两头慢中间快/三角函数/贝塞尔过渡，缺省=到对应时间节点后直接发送目标值，内置过渡可经插件扩展）
- **行动编排脚本**：更强大的编排方案，经中间层有限访问上下文（无沙箱）；脚本 id = 文件名（无扩展名），与静态行动冲突时保留静态并警告
- **临时编排**：经 `run_action` 提供 tracks（轨道部分）执行，执行 id 为 `__temp__`+action_id

## 脚本与插件编写

- **脚本**：定义 `async def run(ctx)`，经 `ScriptContext` 有限访问（快照/设置/归还参数、指定时长过渡到目标值、只读生成器、表情/动画获取与调用）。Python 模块形式或子进程形式（`.js` 等）。示例：[samples/scripts/demo_script.py](samples/scripts/demo_script.py)
- **插件**：定义 `PluginBase` 子类（`load(ctx)`/`unload()`），经完整上下文访问（含行动、事件、插件管理器），主动注册功能，卸载时完全清除。示例：[samples/plugins/demo_plugin.py](samples/plugins/demo_plugin.py)
- 接口细节：[docs/context.md](docs/context.md)、[docs/subprocess.md](docs/subprocess.md)

## 测试

在项目根执行：

```shell
python -m unittest discover -b -s tests
```

## 文档索引

- [docs/context.md](docs/context.md) — 上下文环境接口（含脚本中间层 ScriptContext）
- [docs/subprocess.md](docs/subprocess.md) — 子进程通信线协议
- [vtsp/resources/actions.schema.json](vtsp/resources/actions.schema.json) — 行动编排数据格式
- [vtsp/resources/parameters.json](vtsp/resources/parameters.json) — 参数用途释义（MCP 资源）
