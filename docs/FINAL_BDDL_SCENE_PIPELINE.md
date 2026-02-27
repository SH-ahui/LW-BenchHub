## 最终方案：基于 BDDL 的场景生成与复现（快捷插入版）

本方案是在 `FIXTURE_POSE_RANDOMIZATION_DESIGN.md` 和 `LLM_BDDL_SCENE_GENERATION_DESIGN.md` 的基础上，进一步**收敛和简化**得到的“最终版”：

- **只依赖 BDDL，不再使用 `fixture_randomization` 配置。**
- 以**快捷插入方式**接入，**不改变 object 加载和最终输出到仿真器的业务逻辑**。
- 支持：
  - 指定某个 BDDL 文件加载场景；
  - 从目录中**随机选取**或按默认策略选取一个 BDDL 文件；
  - 若无可用 BDDL，则按当前 floorplan USD 原样加载。
- LLM **只负责生成/修改 BDDL 文件**，不直接操作 fixture / USD；  
  BDDL 中会显式记录当前场景元信息与 fixture 信息，因此后续只凭 BDDL + 原场景即可**生成新的 USD 数据并让仿真器加载复现**。

---

## 一、整体流程（从用户视角）

### 1.1 场景浏览 & BDDL 生成（离线/工具阶段）

1. 用户在 teleop 或其他模式下浏览某个场景，例如：
   - `task: OpenDishwasher`
   - `layout: robocasakitchen-4-2`
2. 系统从当前环境/scene 中提取：
   - 场景标识：`scene_type` / `layout_id` / `style_id` / floorplan `version_id`；
   - 当前 fixture 列表：如 `fridge_1`, `sink_1`, `counter_1`，以及它们在 USD 中的原始位姿；
   - 用户指定的“关注物体名字”（用于引导 LLM，比如“冰箱”“水槽”“灶台”等映射到 fixture name）。
3. 用户以自然语言描述期望的变体场景（例）：
   > “生成冰箱在水槽左边 0.5 米、略微旋转 30° 的场景，并保留其他 fixture 不变。”
4. LLM 接收到：
   - 当前场景 meta（不含实际 USD/fixture 对象，只是名字/类型/原始 pose 的文本描述）；
   - 用户指定的物体名字 + 它们在 fixture 列表中的对应关系；
   - BDDL 模板/规范说明。
5. LLM 输出一份 **BDDL 文件文本**，其中包含：
   - 最小结构的 `define/problem/:domain/:objects/:init/:goal`；
   - 一个扩展段 `(:fixture-poses ...)`，记录所有 fixture 的**目标位姿**（可以是完整集合或只覆盖被修改的 fixture）。
6. 系统/工具校验并将该 BDDL 文本**保存到约定目录**中，例如：
   - `bddl/robocasakitchen-4-2/open_dishwasher/scene_variant_001.bddl`

> 关键：LLM 从不直接操作 fixture / USD，只生成 BDDL；校验逻辑由我们掌控。

### 1.2 运行时加载（teleop / RL / policy）

当再次运行：

```bash
python ./lw_benchhub/scripts/teleop/teleop_main.py --task_config pandaomron \
  [--bddl_path path/to/file.bddl 或 --bddl_dir path/to/dir --bddl_mode random|first]
```

时，流程为：

1. `task_config`（pandaomron.yml）中仍然指定 `task/layout` 等；**不再需要 `fixture_randomization` 段**。
2. 启动流程进入 `LwScene._setup_kitchen_arena`：
   - `KitchenArena` 仍按原逻辑加载 floorplan USD → 得到 `stage`。
3. 在 **解析 fixture 之前**：
   - 若指定了 `--bddl_path`：加载该 BDDL；
   - 若指定了 `--bddl_dir`：按 `--bddl_mode`（如 `random`、`first`）从目录中选一个 BDDL 载入；
   - 若两者都无：跳过 BDDL，按原始 floorplan。
4. 若成功加载 BDDL：
   - 将 BDDL 中的 `(:fixture-poses ...)` 映射为 fixture 最终位姿；
   - 把这些位姿**应用到当前 stage 中对应的 fixture prim** 上；
   - 然后再调用 `parse_fixtures(stage, ...)`，后续 object 加载 & 仿真逻辑与现在完全一致。

> 效果：对于仿真器与上游业务来说，只是“读到了一个已经改好 fixture pose 的 USD”，其余 pipeline 不感知 BDDL 的存在。

---

## 二、关键约束与设计原则

### 2.1 快捷插入、不影响现有业务

- 插入点仍锁定在：`LwScene._setup_kitchen_arena` 中，`KitchenArena` 创建完 `stage` 后、`parse_fixtures` 之前。
- 不修改：
  - object 选择与 placement 流程；
  - env builder / orchestrator / recorder / metrics；
  - 仿真器接口与 dataset 导出格式。
- 所有 BDDL 相关逻辑都**收敛到一小段“stage 预处理”代码** + 若干独立的桥接模块。

### 2.2 丢弃 fixture_randomization 配置

- 最终方案中：
  - **不再需要 `fixture_randomization` 段**；
  - fixture pose 的确定逻辑是：
    1. 有 BDDL → 按 BDDL 设 pose；
    2. 无 BDDL → 用 floorplan 原始 pose。
- 如后续仍需要“随机泛化”，可以：  
  - 通过一个“BDDL 生成器”在离线阶段生成多份带随机变体的 BDDL；  
  - 运行时再从 BDDL 目录中随机选择一份加载，而不是在运行时随机 USD。

### 2.3 LLM 不接触 fixture / USD，只接触 BDDL 文本

- LLM 的职责：把**当前场景元信息 + 用户自然语言** → **BDDL 文本**：
  - 明确写出：
    - 该 BDDL 适用的 `scene_type` / `layout_id` / `style_id`；
    - 所涉及 fixture 名称（必须与当前 USD 中一致，如 `fridge_1`）；
    - 对 fixture 的目标位姿（`(:fixture-poses ...)`）。
- 系统提供：
  - 当前场景 meta（文本形式）；
  - fixture 列表（名称、类别、人类可读描述）；
  - 示例 BDDL 模板。
- 生成后，由**本地程序**检查：
  - fixture 名字是否在当前 floorplan 中存在；
  - 位姿是否合理（范围内、不离开场景 AABB 等，可做粗过滤）；
  - 语法是否合法。
- 检查通过后才写入 `.bddl` 文件。

### 2.4 BDDL 中需要记录的场景信息

为保证后续单凭 BDDL 就能“重建该场景的 fixture 变体”，建议在 BDDL 中增加/约定以下内容：

- 在 `:init` 或注释中加入场景元信息（示例）：

```lisp
; scene_type: robocasakitchen
; layout_id: 4
; style_id: 2
; floorplan_version: vXX
```

或以扩展 section 形式：

```lisp
(:scene-meta
  (scene_type robocasakitchen)
  (layout_id 4)
  (style_id 2)
  (floorplan_version vXX)
)
```

- fixture poses section（本方案核心）：

```lisp
(:fixture-poses
  ; name      x      y      z      rx   ry   rz    ; 角度或弧度，统一约定
  (fridge_1  0.50   1.20   0.00    0    0   90)
  (sink_1    0.00   0.00   0.00    0    0    0)
  (counter_1 1.20   0.30   0.00    0    0    0)
)
```

运行时：
- 如果 BDDL 中的 `scene_type/layout_id/style_id` 与当前 `task_config` 中的 layout 不一致，可以：
  - 直接报错；
  - 或支持“覆盖 layout 配置”的高级用法（不建议默认开启）。

---

## 三、模块与接口规划

### 3.1 BDDL 文件选择策略（加载逻辑）

在 teleop / RL 脚本中（如 `teleop_main.py`），新增可选参数（示意）：

- `--bddl_path`: 显式指定某个 BDDL 文件；
- `--bddl_dir`: 指定一个目录，内部可能有多份 BDDL；  
- `--bddl_mode`:
  - `first`: 取目录中的第一个（按排序）；
  - `random`: 每次随机选一个；
  - `name:<pattern>`：按模式选取（可选扩展）。

在 `create_env_config` / `parse_env_cfg` 中，将解析后的 `bddl_path` 或 `(bddl_dir, bddl_mode)` 写入 `context`，例如：

```python
context.bddl_path = resolved_path_or_none
context.bddl_dir = args_cli.bddl_dir
context.bddl_mode = args_cli.bddl_mode or "first"
```

**LwScene._setup_kitchen_arena** 中调用一个工具函数：

```python
from lw_benchhub.core.bridges.bddl_fixture_bridge import BDDLFixtureBridge

bddl_text = BDDLFixtureBridge.select_and_load_bddl(
    scene_meta={\"scene_name\": self.scene_name, ...},
    bddl_path=context.bddl_path,
    bddl_dir=context.bddl_dir,
    bddl_mode=context.bddl_mode,
)
if bddl_text is not None:
    bddl_spec = BDDLFixtureBridge.parse_bddl(bddl_text)
    fx_specs = BDDLFixtureBridge.bddl_to_fixture_poses(bddl_spec, stage=self.lw_benchhub_arena.stage)
    FixturePoseBridge.apply_fixture_poses_to_stage(self.lw_benchhub_arena.stage, fx_specs)
```

### 3.2 FixturePoseBridge（USD ↔ FixturePoseSpec）

在 `LLM_BDDL_SCENE_GENERATION_DESIGN.md` 中已经给出了整体思路，这里强调其角色：

- **从当前场景导出 fixture 信息给 LLM**：
  - `stage_to_fixture_poses(stage)`：返回所有 fixture 的 `FixturePoseSpec`；
  - 上游 LLM 工具可以把它转成人可读的 JSON/表格，注入 prompt。
- **在运行时根据 BDDL 更新 USD**：
  - `apply_fixture_poses_to_stage(stage, specs)`：只更新对应 fixture prim 的 translate/rotateXYZ。

这保证了：
- 插入式逻辑只关心 `FixturePoseSpec`，不牵扯 BDDL 文本或 LLM；  
- BDDL 和 LLM 只和 `FixturePoseSpec` / 文本打交道，不直接操作 stage。

### 3.3 BDDLFixtureBridge（BDDL ↔ FixturePoseSpec）

在最终方案里，它的核心职责有三点：

1. **解析 BDDL 文本** → `BDDLSpec`（内部结构），并提取：
   - `scene-meta` 信息；
   - `fixture-poses` 信息；
   - 其它 `:init/:goal` 可以保持不变。
2. **将 BDDL 中的 fixture-poses 转成 FixturePoseSpec**：
   - `bddl_to_fixture_poses(spec, stage) -> list[FixturePoseSpec]`；
   - 若只包含部分 fixture，则其余 fixture 维持原 pose（从 stage 读取）。
3. **离线工具中支持“从当前场景导出 BDDL”**：
   - `fixture_poses_to_bddl(specs, base_spec)`：
     - 若有 base_spec（LLM 提供的多轮对话结果），仅替换其中的 `:fixture-poses`；
     - 若无 base_spec，则构造最小 BDDL problem + `:scene-meta` + `:fixture-poses`。

---

## 四、LLM 侧工作流（仅生成 BDDL）

尽管实现不在核心仓库内，这里给出推荐流程，便于日后接入：

1. **准备上下文**：  
   - 通过 FixturePoseBridge 收集当前场景 fixture 列表与位姿；  
   - 将其压缩成适合 LLM 的摘要（例如“冰箱 fridge_1 在 (x,y,z)，水槽 sink_1 在 (x,y,z) …”）；  
   - 加入当前 `scene_type/layout_id/style_id` 等元信息。

2. **用户自然语言指令**：  
   - 指定希望修改的对象名称（人类词汇）和相对关系/距离。

3. **LLM 输出 BDDL 文本**：  
   - 至少包含：
     - `(:scene-meta ...)` 与当前场景一致；
     - `(:fixture-poses ...)` 行为**完整的 fixture pose 列表**（推荐，而不是仅增量），这样更容易复现；
   - 可选：在 `:init/:goal` 中加入更高层次的语义目标。

4. **工具验证 & 保存**：  
   - 检查 fixture 名称是否存在于当前 floorplan；  
   - 检查位姿是否在安全范围（例如不超出场景 AABB）；  
   - 写入 `bddl/{scene}/{task}/xxxx.bddl`。

> 对于未来的自动化流程，可以为 LLM 提供固定 schema（例如 JSON），再转换成 BDDL，进一步降低 LLM 出错概率。

---

## 五、与现有代码的改动范围总结

**新增文件/模块（建议）**：

- `lw_benchhub/core/bridges/fixture_pose_bridge.py`  
- `lw_benchhub/core/bridges/bddl_fixture_bridge.py`  

**修改点（保持极小）**：

- `LwScene._setup_kitchen_arena`：在 `KitchenArena` 创建完 stage 后、`parse_fixtures` 前加入 “加载并应用 BDDL”的逻辑。  
  - 不再调用 `fixture_randomization`；  
  - 逻辑分支只有：
    - 若成功选取/加载 BDDL → 解析并应用 fixture pose；  
    - 若没有 BDDL → 不做任何修改。
- `parse_env_cfg` 或其上游配置处理处：将 `bddl_path` / `bddl_dir` / `bddl_mode` 写入 `context`，以供 `LwScene` 使用。

**不改动**：

- object 加载、placement 与 reset 流程；  
- 仿真器与 dataset 的接口；  
- Teleop / RL / policy / metrics / logging 逻辑。

---

## 六、结语

在这个最终方案中：

- **场景泛化完全通过 BDDL 驱动**，不再依赖运行时的 `fixture_randomization` 配置；  
- LLM 用于“自然语言 → BDDL”这一离线/上游环节，仓库内只需看作“从磁盘读取 BDDL 文件”；  
- 场景构建的唯一插入点仍然是 `LwScene._setup_kitchen_arena` 里的一小段 stage 预处理逻辑，确保对现有 object 加载和仿真器输出**零侵入**；  
- BDDL 文件中显式绑定了“原始场景信息 + fixture 位姿改动”，从而让任意时刻的重新加载都能**可控、可复现**地生成对应 USD 并交给仿真器。

