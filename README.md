# yuu-blender-figurine

**小悠 · Blender 手办工坊｜版本 1.0.0**

面向 Codex 的动漫手办工作流，适用于 Q 版人物、静态摆件、脸部与发型精修，以及拆件、接口设计、数字装拆检查和打样移交。它提供技能指令、记录模板与辅助脚本，帮助保留已确认造型，并让工程版本与验收证据对应。

执行建模需要真实可用的 **Blender CLI 或已连接的 Blender MCP**。本库不提供 Blender、三维生成模型或生成服务；图生三维结果仍需精修与验证。粘土人风格不自动代表可动关节，也不保证与商业配件兼容。

## 安装

在具备内置 `$skill-installer` 的 Codex 中发送：

```text
$skill-installer 请从 https://github.com/hjw200775-ops/yuu-blender-figurine
安装仓库根目录的技能，使用 --path . --name yuu-blender-figurine --ref main。
```

`SKILL.md` 位于仓库根目录，因此根路径 `.` 要配合显式技能名使用。安装器默认写入 `$CODEX_HOME/skills`（默认 `~/.codex/skills`），遇到已有同名目录会拒绝覆盖。安装后确认当前 Codex 环境已经识别该技能，再开始调用；以本机安装器说明为准。

## 使用示例

新角色：

```text
使用 $yuu-blender-figurine，根据我提供的参考图制作约 100 mm 高的 Q 版静态角色。
先记录参考用途与头身比例，建立可编辑工程；交付正面、左右 45° 和侧面对照。
造型确认后再安排拆件，材料和打印工艺暂记为未知。
```

现有工程修面：

```text
使用 $yuu-blender-figurine，继续我提供的 .blend 工程。
本轮只调整脸颊、下颌和前发遮挡，保留服装、姿态与已确认涂装。
先核对工程身份，在新副本中修改，交付同机位前后图和待确认项。
```

请提供参考图；已有工程、验收记录或成品尺寸、材料、涂装要求时一并提供。技能按当前阶段选择工作，不要求每次局部修改都重新建模或执行全部流程。

## 目录

| 路径 | 内容 |
| --- | --- |
| [SKILL.md](SKILL.md) | 入口与分阶段工作流程 |
| `references/` | 造型、Blender 执行、装配、几何证据、交付及测试范围 |
| `scripts/` | 只读工程探测、单边配合余量计算 |
| `assets/` | 任务与验收模板、案例来源指纹、图标 |
| `agents/openai.yaml` | 技能显示信息与调用配置 |

## 配套脚本

以下 Bash 示例从仓库根目录执行；先创建 `outputs/`，将示例工程路径替换为真实绝对路径，并确保 `blender` 可执行。两个脚本均拒绝覆盖已有输出文件。

### 只读工程探测

```bash
mkdir -p outputs
blender --background --factory-startup --disable-autoexec /path/to/model.blend \
  --python-exit-code 1 --python scripts/blender_probe.py -- \
  --expected-file /path/to/model.blend --out outputs/probe.json
```

记录文件身份、前后 SHA-256、版本、单位、求值网格、贴图与基础拓扑，不保存或修改源工程；可用 `--expected-sha256` 核对预期指纹。脚本必须在 Blender 内运行，不能直接用普通 Python 执行。

探测范围限于当前上下文的求值网格，实例仅记录而不展开；成功输出不等于完成自交、真实壁厚、闭合性或装拆认证。`--disable-autoexec` 会影响依赖 Python 驱动的工程，需另核对求值结果。Windows 命令及细节见 [Blender 执行说明](references/blender-execution.md)。

### 单边配合余量

```bash
python3 scripts/fit_budget.py --per-side-gap-mm 0.075 \
  --coating-peg-um 30 --coating-socket-um 30 \
  --process-consumption-mm 0.01 --out outputs/fit.json
```

仅需 Python 标准库。示例从 0.075 mm 单边间隙中扣除两侧各 30 μm 干膜及 0.01 mm 工艺预算，名义剩余 0.005 mm。输入为指定方向的单边隙，不能当作直径间隙；省略工艺预算时相关结果保留 `null`。正余量不证明实物可装，也不验证输入尺寸或受力。

## 验证范围与交付边界

[既有测试记录](references/tested-scope.md)包含 Linux Blender 4.3.2 下的 16 项探测检查，以及 Python 下的 10 项余量计算与错误输入检查。仓库不附测试代码和原始日志；这些数量不代表完整制造认证。Windows、Blender 5.3.1、实际 MCP 通道与原手办工程未在这组测试中实测。

外观仍需人工视觉确认；数字几何、双向装拆和实体试装分别验收。尚无人工视觉决定或实体试装结果时，分别标为 `PENDING_USER`、`PENDING_PHYSICAL`；未运行的数字检查记为 `NOT_RUN`，不能用渲染图或脚本返回成功替代。

大河案例仅保留历史报告摘要与来源指纹，未在技能创建时重跑原工程；其尺寸、接口和冻结决定不作为其他角色的默认值。原始 PDF、模型和贴图不随库分发。

`.gitignore` 排除 `outputs/`、`renders/`、`logs/` 及 `.blend`、STL、PDF 等项目产物。探测 JSON 会包含工程和贴图的真实本机路径，公开分享报告前请检查内容。

## 许可

许可待维护者另行指定。
