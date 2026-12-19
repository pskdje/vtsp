# 子进程通信

## 概述

子进程是脚本与插件的**运行形式**（主要服务于非 Python 语言），允许使用不同的编程语言（不限于 Python）编写脚本或插件。协议处理由 `zeromcp.jsonrpc` 负责，`vtsp.subprocess.protocol` 为中间层封装，防止依赖更换时影响其余模块。

子进程的 STDIO 管道各有用途：

- **stdin**：输入数据（父进程 → 子进程），必须按协议格式传输
- **stdout**：输出数据（子进程 → 父进程），必须按协议格式传输
- **stderr**：输出任意数据（子进程 → 父进程），不受协议约束，由父进程写入统一日志

## 帧格式

- 每帧为**单行 JSON 对象**（UTF-8），以换行结尾
- 请求：`{"jsonrpc":"2.0","id":<int>,"method":"<方法名>","params":{...}}`
- 响应：`{"jsonrpc":"2.0","id":<int>,"result":...}` 或 `{"jsonrpc":"2.0","id":<int>,"error":{"code":<int>,"message":"..."}}`
- 通知（无需响应）：`{"jsonrpc":"2.0","id":null,"result":...}`；方法通知 `{"jsonrpc":"2.0","id":null,"method":"<方法名>","params":...}`
- 数据错误 → 父进程向子进程发送错误信息；若 1 秒内未处理（未恢复输出合法帧）则关闭子进程并向用户报告错误

## 握手时序

1. 父→子（stdin）**首帧为模式帧**：`{"mode":"script"|"plugin"}`，告知子进程处于脚本还是插件模式
2. 子→父（stdout）须在 **5 秒内**输出任一合法 JSON-RPC 帧（建议通知 `{"jsonrpc":"2.0","id":null,"result":{"ready":true}}`）
3. 5 秒内无任何操作 → 判启动失败，结束进程并向用户报告错误

## JSON-RPC 方法集

### 子进程侧方法（子进程实现，父进程调用）

| 方法 | 模式 | 参数 | 返回 |
| ---- | ---- | ---- | ---- |
| `run` | script | `{params?}`：可选脚本运行参数 | `{"ok": true, "result": ...}`；`result` 为脚本 `run()` 返回值 |
| `load` | plugin | 无 | `{"ok": true, "name": "<插件名>"}`；`name` 为插件名 |
| `unload` | plugin | 无 | `{"ok": true}` |

### 上下文方法（父进程实现，子进程调用）

父进程按模式在 `RpcRegistry` 注册并转发到上下文环境。**脚本模式**注册：

| 方法 | 参数 | 返回 |
| ---- | ---- | ---- |
| `context/get_snapshot` | `{names?}`：参数名过滤列表，缺省返回全部 | `dict[str, float] \| null`；`null` = 未连接且无快照 |
| `context/set_parameters` | `{items}`：参数目标列表，元素 `{name, value, weight?}` | `bool`；成功 `true`（进入重发集合，未连接也登记） |
| `context/transition_parameters` | `{items}`：每项 `{name, value, weight?, duration, easing?}` | `null`；未受控/`duration` 非法/`easing` 参数非法 → JSON-RPC 错误；`easing` 未知类型经父进程 `warnings` 告警回退 `linear` |
| `context/return_parameters` | `{names}`：要归还的参数名列表 | `null` |
| `context/generators/names` | 无 | `list[str]`：生成器名列表 |
| `context/generators/sample` | `{name, config?}`：`name` 生成器名，`config` 生成器配置（缺省 `{}`） | `float`：采样值；未知生成器抛错误 |
| `context/get_expressions` | 无 | `list[dict] \| null`；元素 `{name, file, active}`（name 去扩展名）；`null` = 未连接 |
| `context/use_expression` | `{name, active?}`：`name` 表情名，`active` `true` 激活 / `false` 停用（缺省 `true`） | `bool`：成功与否；名称未匹配抛错误 |
| `context/get_animations` | 无 | `list[dict] \| null`；元素 `{name, file, type}`（name 去扩展名）；`null` = 未连接 |
| `context/use_animation` | `{name}`：动画名 | `bool`：成功与否；名称未匹配抛错误 |

**插件模式**在脚本模式全部方法之上，额外注册：

| 方法 | 参数 | 返回 |
| ---- | ---- | ---- |
| `context/get_live_parameters` | 无 | `dict[str, float] \| null`：全部参数名 → 当前值；`null` = 未连接 |
| `context/run_action` | `{action_id, tracks?}`：行动/脚本 id；`tracks` 为临时轨道编排列表（提供时按 `__temp__`+`action_id` 执行） | `dict`：`{status, action_id}`；静态行动与脚本均后台启动后立即返回；已有脚本在运行时再次执行脚本抛错误（脚本互斥） |
| `context/actions/list` | 无 | `list[str]`：已加载行动 id |
| `context/actions/get` | `{action_id}`：行动 id | `dict \| null`；`null` = 未找到 |
| `context/register_extension` | `{key, obj}`：`key` 扩展键名，`obj` 扩展对象（须可 JSON 序列化） | `null` |
| `context/unregister_extension` | `{key}`：扩展键名 | `bool`：是否存在并已注销 |
| `context/subscribe_event` | `{event_name}`：事件名（wire 名） | `null`；父进程随后推送 `event/<事件名>` 通知帧 |
| `context/unsubscribe_event` | `{event_name}`：事件名（wire 名） | `null` |
| `context/get_status` | 无 | `dict`：状态快照 |
| `context/request_shutdown` | 无 | `bool`：是否已请求退出（配置拒绝时 `false`） |
| `context/plugins/list` | 无 | `list[str]`：插件名列表 |
| `context/plugins/load` | `{path}`：插件文件路径 | `str`：插件名 |
| `context/plugins/unload` | `{name}`：插件名 | `null` |

## 事件推送（仅插件模式）

- 子进程插件经 `context/subscribe_event` 订阅（参数含事件名）
- 父进程保留返回的订阅句柄并登记归属；事件到达时向该子进程发送方法通知帧：`{"jsonrpc":"2.0","id":null,"method":"event/<事件名>","params":{数据}}`
- 插件卸载时父进程按登记统一取消订阅（见[上下文环境](context.md)接口[OwnedContext](context.md#ownedcontext-插件包装) / [事件订阅句柄](context.md#事件订阅句柄)）

## 解释器映射

- 读取配置 `interpreters`（扩展名 → 解释器映射）确定用哪个程序执行目标文件；无定义则尝试直接执行
- `.py` 文件固定经本包参考实现运行（`sys.executable -m vtsp.subprocess.harness <file>`），不查映射

## 中间层接口（`vtsp.subprocess.protocol`）

```python
MODE_SCRIPT = "script"; MODE_PLUGIN = "plugin"
```

子进程模式常量：`script` 行动编排脚本 / `plugin` 插件。

```python
class RpcError(Exception):
    # code, message, data
```

JSON-RPC 错误：`code` 错误码，`message` 错误消息，`data` 附加数据。

```python
class RpcRegistry:
    def method(self, func, name=None)
    async def dispatch_async(self, frame) -> str | None
    peer   # 事件推送回写目标（spawn 后由 SubprocessManager 绑定）
```

- `method(func, name=None)`：注册处理方法。`func` 为处理函数（async）；`name` 为方法名，缺省用函数名
- `dispatch_async(frame)`：异步分发一帧。`frame` 为请求帧（dict/str/bytes）；返回写回输出流的帧字符串（通知返回 `None`）

```python
def register_context_methods(registry, ctx, *, mode, extension_keys=None, subscriptions=None)
```

按模式注册上下文转发方法（父进程侧，供子进程经 JSON-RPC 调用）：

- `registry`：目标 `RpcRegistry`
- `ctx`：上下文环境（`DefaultContext` 或等价对象）
- `mode`：子进程模式；脚本模式不注册行动/事件等扩展方法，插件模式全量
- `extension_keys`：可选收集列表，子进程插件注册的扩展键写入其中（供卸载时清理；未传则仅转发不收集）
- `subscriptions`：可选收集列表，子进程插件订阅登记 `[(事件名, DisposableCallable)]`（供卸载时取消订阅）

```python
def encode_frame(msg) -> str
def decode_frame(frame) -> dict
```

- `encode_frame(msg)`：`msg` 消息字典；返回单行 JSON 帧字符串（含换行，UTF-8）
- `decode_frame(frame)`：`frame` 帧（str/bytes）；返回消息字典；非 JSON 对象抛 `ValueError`

```python
class RpcPeer:    # JSON-RPC 对端（双向请求与响应）
    def __init__(self, reader, writer, registry, *, data_error_timeout=1.0, on_closed=None)
    async def call(self, method, params=None, *, timeout=5.0) -> Any
    async def notify(self, result) -> None
    async def notify_method(self, method, params=None) -> None   # 事件推送
    async def start() / stop()
    closed   # 读循环是否已结束
```

- 构造参数：`reader` 输入流（对端输出）；`writer` 输出流（对端输入）；`registry` 本地 `RpcRegistry`（处理对端发来的请求）；`data_error_timeout` 数据错误后等待对端恢复的超时（秒，默认 1.0）；`on_closed` 读循环结束回调（对端关闭/EOF）
- `call(method, params=None, *, timeout=5.0)`：发送请求并等待响应。`method` 方法名；`params` 参数字典；`timeout` 响应等待上限（秒），超时/对端关闭抛 `RpcError`；返回对端结果
- `notify(result)`：发送结果通知帧（id=null，无需响应）
- `notify_method(method, params=None)`：发送方法通知帧（id=null，事件推送用）。`method` 方法名（如 `event/ModelAnimationEvent`）；`params` 通知参数
- `start()`：启动读循环；`stop()`：停止读循环并等待/取消请求任务
- `closed`：读循环是否已结束

`SubprocessManager`（`vtsp.subprocess.manager`）负责 spawn/握手/超时/管道/清理：

```python
class SubprocessManager:
    async def spawn(self, path, mode, *, registry=None, interpreter=None) -> str   # proc_id
    async def call(self, proc_id, method, params=None, *, timeout=5.0) -> Any
    async def terminate(self, proc_id) -> None
    async def stop_all(self) -> None
```

- `spawn(path, mode, *, registry=None, interpreter=None)`：启动子进程。`path` 目标文件路径；`mode` `script`/`plugin`；`registry` 父进程侧 `RpcRegistry`（供子进程调用上下文方法）；`interpreter` 解释器程序（覆盖 config `interpreters` 映射）；返回进程 id（proc_id）
- `call(proc_id, method, params=None, *, timeout=5.0)`：向子进程发送请求并等待响应；返回调用结果（参数同 `RpcPeer.call`）
- `terminate(proc_id)`：终止子进程
- `stop_all()`：终止全部子进程

- 子进程可主动发通知（如 `action/done`）
- 子进程退出/崩溃 → 父进程清理并注销
- stderr 任意文本 → 父进程统一日志（`[proc-N stderr]` 前缀，DEBUG 级别）

## 参考实现（`vtsp.subprocess.harness`）

`python -m vtsp.subprocess.harness <目标文件>` 为该线协议的 Python 参考实现，供其他语言参照，也允许对 `.py` 脚本/插件以子进程形式自选隔离运行。

- 不设命令行模式参数：运行模式经 stdin 首帧模式帧指明；模式帧缺失或无效即协议错误，向 stderr 报告后退出
- 脚本模块需定义 `async def run(ctx)`；插件模块需定义 `PluginBase` 子类
- 子进程侧上下文代理：
  - `_RemoteContext`（插件）：完整上下文，含 `plugins`/`get_status()`/`request_shutdown()`（经 `context/*` 转发）；`register_extension`/`unregister_extension`/`subscribe_event` 为同步接口，入队后由 `flush()` 统一发送
  - `_RemoteScriptContext`（脚本）：受限（快照/设置/归还/生成器/表情/动画），不含行动存储、行动执行、事件等
  - 两者的 `log` 写 stderr 自由通道（非协议方法）
- `_reconfigure_stdio` 将 stdin/stdout/stderr 重配为 UTF-8，保证跨平台中文不乱码

## 其他语言参考

`samples/scripts/demo_script.js`（脚本模式）与 `samples/plugins/demo_plugin.js`（插件模式）为 Node.js 完整线协议运行时（需 node 且 config `interpreters` 含 `.js` 映射），各自实现：模式帧握手、`run`/`load`/`unload`、`context/*` 调用、插件模式事件通知（`event/` 通知帧）处理；事件通知输出走 stderr（协议外通道）。

## 相关文档

- 上下文环境接口：[context.md](context.md)
- 协议中间层实现：[vtsp/subprocess/protocol.py](../vtsp/subprocess/protocol.py)
- 参考实现：[vtsp/subprocess/harness.py](../vtsp/subprocess/harness.py)
