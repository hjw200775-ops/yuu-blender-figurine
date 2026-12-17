# 调用 Blender 与保存工程

## 选择执行通道

使用用户明确选择的环境。连接的 Blender MCP 可用于场景查询和交互编辑，后台 CLI 适合独立复核、批处理和重开。发现工具时读取实际 schema，不猜测 MCP 方法名或端口。

MCP 每次进入写操作前先核对 bpy.data.filepath、场景、对象样本及版本。连接到错误文件时先切到正确的独立副本或换后台通道。MCP 不可用不代表 Blender 不可用。

在 Windows 可通过 Get-Command blender -ErrorAction SilentlyContinue 查找可执行文件，再核对用户已配置的 Blender 目录。使用完整 PowerShell 命令名，避免别名冲突。Linux 使用 command -v blender。记录实际 --version 输出。

优先使用源工程所需的 Blender 版本。低版本能打开高版本文件不代表功能兼容。出现较新文件版本、缺少数据类型或求值警告时记录差异，使用匹配版本继续正式编辑。兼容性实验只保存为独立实验副本，不把转换结果替换正式基线。

## 只读基线探测

先确定已存在的工程绝对路径及脚本根目录。在 PowerShell 中可使用以下形式，变量值须替换成当前发现的真实路径。

```powershell
$blenderExecutable = 'C:\path\to\blender.exe'
$sourceBlend = 'D:\project\baseline.blend'
$skillDirectory = 'C:\path\to\yuu-blender-figurine'
$probeOutput = 'D:\project\new_run\baseline_probe.json'
$sourceFingerprint = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceBlend).Hash.ToLowerInvariant()
& $blenderExecutable --background --factory-startup --disable-autoexec $sourceBlend --python-exit-code 1 --python "$skillDirectory\scripts\blender_probe.py" -- --expected-file $sourceBlend --expected-sha256 $sourceFingerprint --out $probeOutput
if ($LASTEXITCODE -ne 0) { throw 'Blender probe failed. Read the log before editing.' }
```

Linux 采用相同参数顺序。

```bash
blender --background --factory-startup --disable-autoexec /project/baseline.blend --python-exit-code 1 --python /skills/yuu-blender-figurine/scripts/blender_probe.py -- --expected-file /project/baseline.blend --out /project/new_run/baseline_probe.json
```

先创建输出目录，并选择未被占用的输出文件名。探测脚本拒绝覆盖已有 JSON。 --python-exit-code 必须在执行脚本参数前生效。Blender 按参数顺序执行，加载工程后再设置渲染输出和采样。

--disable-autoexec 会影响依赖 Python 驱动或加载时脚本的工程。需要这些功能时先核实可信来源及功能依赖，在受控副本显式启用并记入日志。不要把禁用驱动后得到的快照当成原项目完整求值结果。

该脚本的命令行入口面向独立后台进程。MCP 交互查询可按同样字段读取当前内存场景，但磁盘哈希不能证明未保存的内存状态与磁盘一致。不要在 GUI 会话中直接运行会解析 sys.argv 的命令行入口并把结果当作已保存工程复核。

## 探测脚本的范围

blender_probe.py 只读取文件与场景并写 JSON，报告文件身份、版本、场景单位、求值网格指纹、变换、贴图和基础拓扑信息。它不会修复模型，也不对自交、最小壁厚、装拆、相似度或生产可行性作认证。

当报告存在单位未确认、几何实例未覆盖、贴图缺失或求值错误时，将对应项目留作未验证。若需完整实例审计，按 depsgraph 实际实例扩展世界几何。输出 mm 包围盒必须核对 scene.unit_settings 和任务的单位约定。真实成品比例未校准时不要从包围盒推断制造尺寸。

## 可恢复的建模写操作

1. 记录源文件 SHA-256，复制为明确命名的新工程。解析完整绝对路径后比较，确保保存路径不同于源文件。
2. 使用数据 API 操作对象。依赖 bpy.ops 时显式指定 active object、选择集合、模式、视图层与上下文。
3. 将修改限制到任务记录中的对象，保留 UV、材质、关键相机和对象映射。改动前后检查数据指纹。
4. 输出阶段工程，再独立进程重开和实际渲染。检查贴图资源在交付环境可解析，不删除或移动用户的原贴图库。
5. 确认源哈希未变。把意外变更及时报告，优先从备份恢复本轮副本。

## 性能与恢复

对 RTX 5060 Laptop 8GB 等环境先用低分辨率、小样本验证设备。记录真实 Blender 与驱动可用性，不保证所有机器都支持同一后端。

OOM 后先减少渲染采样、测试分辨率、临时缓存或非必要并发，分批执行。必要时切换可用设备。不要为了通过测试无说明地降低最终模型细节。

## 官方依据

已用本环境 Blender 4.3.2 的 --help 核对后台、参数顺序和 Python 异常退出参数。官方命令行说明见 https://docs.blender.org/manual/en/latest/advanced/command_line/arguments.html 。执行其他版本前以该版本实际帮助和 API 为准。
