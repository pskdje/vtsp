# 上下文环境接口

## 概述

插件本体提供统一的上下文环境（`vtsp.context.Context`），供插件访问；行动编排脚本通过中间层（`ScriptContext`）有限访问上下文环境。

- **插件**：可访问完整上下文环境（含行动存储、行动执行、VTS 事件、插件管理器、状态、退出请求），并主动注册自己的功能。
- **行动编排脚本**：经 `ScriptContext` 有限访问（快照/设置/过渡/归还参数、只读生成器、表情/动画获取与调用、打印信息），不接触行动存储、行动执行、事件、插件管理。

脚本与插件均有 **Python 模块**（进程内）与 **子进程**（JSON-RPC 转发）两种形式，行为一致；子进程形式的上下文代理见[子进程通信](subprocess.md)。

## Context 抽象基类

`vtsp.context.Context` 为抽象基类（ABC），`DefaultContext` 为默认实现。模块化架构下可定义其他实现。

### 属性

| 属性 | 类型 | 说明 |
| ---- | ---- | ---- |
| `logger` | `Logger` | 统一日志记录器（全程序单例） |
| `generators` | `GeneratorRegistry` | 参数生成器注册表 |
| `transitions` | `TransitionRegistry` | 参数过渡器注册表（关键帧段 easing） |
| `actions` | `ActionStore` | 行动存储（静态编排数据） |
| `scripts` | `ScriptManager` | 行动编排脚本管理器 |
| `plugins` | `PluginManager` | 插件管理器（未装配时访问抛 `RuntimeError`） |
| `running_script` | `str \| None` | 当前正在运行的脚本 id（无则 `None`；脚本互斥） |

### 方法

每个方法先列用途说明，再列参数与返回值；VTS 未连接时的降级语义见[未连接降级语义](#未连接降级语义)。

```python
def log(message: str) -> None
```
打印信息，输出到统一日志 DEBUG 级别。
- `message`：要打印的信息内容
- 返回：无

```python
async def get_live_parameters() -> dict[str, float] | None
```
获取 VTS 实时参数，读取后缓存结果作为快照。
- 参数：无
- 返回：全部 Live2D 参数名 → 当前值；未连接（或上游 `NetworkError`）返回 `None` 且不更新快照

```python
async def get_snapshot_parameters(names: list[str] | None = None) -> dict[str, float] | None
```
获取快照参数；快照为空或距上次更新超 60 秒（新鲜度阈值）时内部先执行一次获取实时参数刷新快照。
- `names`：参数名过滤列表，缺省返回全部
- 返回：快照参数；未连接且无快照返回 `None`（已有快照仍返回旧快照，不触达上游）

```python
async def set_parameters(items: list[ParamTarget | dict[str, Any]], *, hold: bool = True) -> bool
```
设置参数；`hold` 决定受控保持或立即注入。
- `items`：参数目标列表；元素为 `ParamTarget` 对象或字典 `{name, value, weight?}`
- `hold`：`True` 进入重发集合（受控保持直至归还；未连接也登记，连接后生效）；`False` 立即注入一次
- 返回：成功 `True`；`hold=False` 且未连接（或上游 `NetworkError`）返回 `False`；参数校验失败抛 `ValueError`

```python
async def transition_parameters(items: list[dict[str, Any]]) -> None
```
指定时长从当前受控值过渡到目标值（起点 = `set_parameters` 登记并保持的手动集值）。
- `items`：每项 `{name, value, weight?, duration, easing?}`
- `duration`：过渡时长（秒，必填且 > 0）
- `easing`：`None`/字符串/过渡器对象（对齐行动编排数据 `#/definitions/transition`）；缺省 `linear`；未知类型名经 `warnings` 告警并回退 `linear`（可用 `-W`/`warnings` 参数改变行为），参数非法抛 `ValueError`
- 返回：无；参数未受控（不在手动集）、`duration` 缺失或非正、参数校验失败均抛 `ValueError`；任一项非法不登记任何过渡（整体原子）
- 说明：数据校验在本层完成（`duration` 检查、easing 预验证），未受控检查与过渡登记在 `ActionRunner`；过渡窗口内按 easing 曲线插值发送（与行动轨道共用段内插值），窗口结束转为普通手动保持；过渡期间每 tick 写 `_last_values`（含插值），`values()` 对存在过渡条目的参数返回当前插值；过渡被 `release`/`restore_all`/再次 `set_parameters` 同名/`start_action` 覆盖时取消

```python
async def return_parameters(names: list[str]) -> None
```
归还参数，优先恢复快照值一次后停止控制。
- `names`：要归还的参数名列表
- 返回：无

```python
async def restore_all() -> list[str]
```
恢复全部受控参数并归还控制。
- 参数：无
- 返回：当前仍受控的参数名；恢复后停止控制，由 VTS 自动恢复

```python
async def run_action(action_id: str, tracks: list[dict[str, Any]] | None = None) -> dict[str, Any]
```
执行行动（静态行动 → 行动编排脚本 → 临时编排）。
- `action_id`：行动/脚本 id；提供 `tracks` 时作为临时编排标识名
- `tracks`：临时轨道编排列表（仅轨道部分）；提供时按 `__temp__`+`action_id` 执行临时编排
- 返回：`{"status": "running", "action_id": ...}`；静态行动与脚本均后台启动后立即返回（脚本不阻塞等待完成）；未找到行动或脚本抛 `ValueError`
- 说明：临时编排的标识名须与已有行动/脚本不同（冲突校验在 MCP 服务端层执行，上下文层不校验）；脚本执行互斥——已有脚本在运行时再次执行脚本（任意 id）抛 `ValueError`；静态行动与临时编排不受互斥限制（重复执行时替换当前行动）

```python
async def get_expressions() -> list[dict[str, Any]] | None
```
获取模型可用表情列表（`name` 已去扩展名）。
- 参数：无
- 返回：元素 `{name, file, active}`；未连接返回 `None`；模型未加载返回空列表（非错误）

```python
async def use_expression(name: str, *, active: bool = True) -> bool
```
调用表情（激活/停用）。
- `name`：表情名（去扩展名；也接受带扩展名的文件名）
- `active`：`True` 激活，`False` 停用
- 返回：成功 `True`；未连接或上游 `NetworkError`/APIError 返回 `False`；名称未匹配抛 `ValueError`

```python
async def get_animations() -> list[dict[str, Any]] | None
```
获取模型可用动画列表（`name` 已去扩展名）。
- 参数：无
- 返回：元素 `{name, file, type}`；未连接返回 `None`；模型未加载返回空列表

```python
async def use_animation(name: str) -> bool
```
调用动画（经模型热键触发）。
- `name`：动画名（去扩展名；也接受带扩展名的文件名）
- 返回：成功 `True`；未连接或上游 `NetworkError`/APIError 返回 `False`；名称未匹配抛 `ValueError`
- 说明：动画经 `TriggerAnimation`/`ChangeIdleAnimation` 类型热键触发；模型未给某动画配置此类热键即无法触发

```python
def subscribe_event(model: type[T] | str, handler: Any) -> DisposableCallable
```
订阅 VTS 事件并挂接处理器。
- `model`：事件数据模型类型或事件名（wire 名）
- `handler`：事件处理器（同步或异步函数，接收事件数据）
- 返回：订阅句柄（见[事件订阅句柄](#事件订阅句柄)）

```python
def handle_event(model: type[T] | str, handler: Any) -> DisposableCallable
```
注册 VTS 事件处理器（不立即订阅）。
- 参数同 `subscribe_event`
- 返回：订阅句柄；`dispose` 语义同 `subscribe_event`

```python
def register_extension(key: str, obj: Any) -> None
```
插件注册功能（扩展）。
- `key`：扩展键名（唯一标识；插件卸载时按登记清除）
- `obj`：扩展对象（任意类型；子进程插件形式须可 JSON 序列化）
- 返回：无

```python
def unregister_extension(key: str) -> bool
```
注销扩展。
- `key`：扩展键名
- 返回：是否存在并已注销

```python
async def get_status() -> dict[str, Any]
```
获取状态快照。
- 参数：无
- 返回：状态快照（StatusView 锁保护副本；未提供状态视图时返回 `{}`）

```python
async def request_shutdown() -> bool
```
请求退出。
- 参数：无
- 返回：`True` 已发起退出；被配置拒绝（`allow_request_shutdown=False`）或未提供退出回调时返回 `False` 并告警

### 未连接降级语义

VTS 未连接（`connected` 为 False）或上游 `NetworkError`（`coovts.errors`）时：

| 方法 | 行为 |
| ---- | ---- |
| `get_live_parameters` | 返回 `None`，不更新快照 |
| `get_snapshot_parameters` | 快照为空或超 60 秒未更新时先取实时刷新；刷新失败（未连接）时已有快照仍返回旧快照，否则返回 `None` |
| `set_parameters(hold=False)` | 返回 `False`，不注入 |
| `set_parameters(hold=True)` | 一律登记重发集合并返回 `True`（未连接也登记，连接后 tick 自动生效） |
| `transition_parameters` | 未受控抛 `ValueError`；未连接不影响登记（连接后 tick 生效） |
| `get_expressions` / `get_animations` | 返回 `None`（模型未加载时返回空列表，非错误） |
| `use_expression` / `use_animation` | 返回 `False`（不抛上游异常） |

### 名称匹配语义

表情与动画的名称匹配统一为**去扩展名后严格相等**：

- 表情扩展名：`.exp3.json`、`.exp.json`
- 动画扩展名：`.motion3.json`、`.motion.json`

`use_expression`/`use_animation` 接受去扩展名后的名字，也接受带扩展名的文件名（内部再去扩展名）。未匹配 → 抛 `ValueError`（MCP 层转 `McpToolError`）；上游 APIError（表情文件无效、热键不存在、模型未加载、热键冷却）→ 返回 `False` 并告警。

## ScriptContext 脚本中间层

`vtsp.scripts.ScriptContext` 是行动编排脚本访问上下文环境的**受限代理**（中间层）。进程内脚本直接持有；子进程脚本经 JSON-RPC 转发（`_RemoteScriptContext`），行为一致。

### 接口

方法签名如下（除下列差异外，各方法与 `Context` 同名方法语义、参数、返回一致）：

```python
class ScriptContext:
    def log(message: str) -> None
    async def get_snapshot_parameters(names: list[str] | None = None) -> dict[str, float] | None
    async def set_parameters(items: list[dict]) -> bool
    async def transition_parameters(items: list[dict]) -> None
    async def return_parameters(names: list[str]) -> None
    async def get_expressions() -> list[dict] | None
    async def use_expression(name: str, *, active: bool = True) -> bool
    async def get_animations() -> list[dict] | None
    async def use_animation(name: str) -> bool
    generators   # 只读：await names() / await sample(name, config)
```

差异：

- `set_parameters`：固定 `hold=True`（进入重发集合，未连接也登记返回 `True`），无 `hold` 参数
- `generators`：async 只读代理（`Context.generators` 为同步 `GeneratorRegistry`）
- `log`：模块形式带 `[脚本 id]` 前缀

### 不暴露的能力

脚本中间层**不含**：行动存储（`actions`）、行动执行（`run_action`）、实时参数（`get_live_parameters`）、VTS 事件（`subscribe_event`/`handle_event`）、扩展注册（`register_extension`/`unregister_extension`）、状态（`get_status`）、退出请求（`request_shutdown`）、插件管理器（`plugins`）、参数过渡器注册表（`transitions`）。

### 脚本模块约定

进程内脚本模块需定义：

```python
async def run(ctx: ScriptContext):
    ...
```

脚本 id = 文件名（无扩展名）；与静态行动 id 冲突时保留静态数据并警告。需要时加载、用完即卸载。

## OwnedContext 插件包装

`vtsp.plugins.OwnedContext` 是插件加载时包装上下文的归属记录层（`PluginManager._load_module`/`_load_subprocess` 使用）：

- `register_extension`：记录扩展键（`keys`）后转发到真实上下文
- `subscribe_event`/`handle_event`：记录订阅（`subscriptions`，元素 `(事件名, DisposableCallable)`）后转发
- `log`：带 `[插件 名]` 前缀
- 其余成员经 `__getattr__` 转发到真实上下文

插件卸载（`PluginManager.unload`）时按登记**统一清理**：先调插件 `unload()` → 逐个取消事件监听 → 逐个清除扩展 → 终止子进程（如有）。子进程插件经协议 `context/subscribe_event` 订阅时，父进程把生成的句柄记入同款收集列表，卸载时统一取消。插件自身的 `unload()` 不负责取消监听（父进程兜底）。

## 事件订阅句柄

`subscribe_event`/`handle_event` 返回 `DisposableCallable`（可调用对象，另有 `async dispose()` 释放订阅）。

多订阅方共享安全：`dispose()` **只从该事件注册移除本处理器**；该事件不再有任何处理器时才真正向 VTS 退订。注册已被删除时 `dispose` 直接返回；断连时 `dispose` 不发送退订帧。

## 相关文档

- 行动编排数据格式：[actions.schema.json](../vtsp/resources/actions.schema.json)
- 子进程通信线协议：[subprocess.md](subprocess.md)
- 插件管理器实现：[vtsp/plugins/manager.py](../vtsp/plugins/manager.py)
- 脚本管理器实现：[vtsp/scripts/manager.py](../vtsp/scripts/manager.py)
