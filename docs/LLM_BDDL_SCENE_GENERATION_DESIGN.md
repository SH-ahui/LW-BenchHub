# LLM + BDDL 场景生成与复现场景规划方案（基于 Fixture 插入式方案升级）

本文在 `FIXTURE_POSE_RANDOMIZATION_DESIGN.md` 的基础上，规划一套**在不影响现有逻辑**的前提下，引入 **LLM + BDDL** 的场景构建与泛化方案：

- 支持用户用自然语言描述目标（如“生成冰箱在水槽左侧 0.5 米的场景”）。
- LLM 将意图转为 **BDDL 样式 / BDDL 扩展**（包含 fixture 位姿约束）。
- 系统根据 BDDL 约束**生成/修改场景**，并将结果写回 **BDDL 文件**。
- 后续任意时间只凭 BDDL，即可**重新加载并复现**相同的 fixture 布局（与当前的 USD + teleop 流程解耦）。

整体思路是：在现有“插入式 fixture 位姿随机化”模块外，增加一条 **“BDDL ⇄ fixture poses ⇄ USD stage”** 的转换链路，并通过 LLM 自动为用户构造/修改 BDDL。

---

## 一、需求与约束回顾

1. **在现有插入式方案上升级**  
   - 现有方案：在 `LwScene._setup_kitchen_arena` 中，`KitchenArena` 加载好 USD 后、`parse_fixtures` 之前，对 `stage` 中 fixture prim 的 `xformOp:translate` / `xformOp:rotateXYZ` 做随机化（或配置化）修改。
   - 升级目标：在此基础上，允许“来自 BDDL 的 fixture 位姿约束”替代/叠加当前随机化逻辑。

2. **不影响其他逻辑**  
   - object 的选择 / 采样 / placement 流程保持不变。
   - teleop / RL / policy / recorder / metrics 等模块保持不变。
   - 仅在“场景构建前期、fixture 解析之前”插入 BDDL 相关逻辑。

3. **BDDL 作为“场景真相源（source of truth）之一”**  
   - BDDL 中需要有能表达 fixture pose 的结构（可为标准 BDDL 的扩展字段）。
   - USD/Fixture 层与 BDDL 的关系是可逆的：
     - **从 BDDL -> USD**：按 BDDL 中约束设置 fixture 位姿，构造场景。
     - **从 USD/Fixture -> BDDL**：当前场景中的 fixture 最终位姿（包括 LLM 决策后）以 BDDL 形式保存。

4. **LLM 接入约束**  
   - LLM 接受自然语言（中文/英文）描述与当前可用 fixture 列表，输出：
     - 结构化目标（如“冰箱实例 `fridge_1` 放在 `sink_1` 左侧 0.5 米”）。
     - 对应的 BDDL 片段（或完整 BDDL problem）：
       - `:objects`：涉及到的 fixture/object 名称。
       - `:init` 或扩展 section：约束 fixture pose / 相对关系。
   - 系统会在写入/执行前校验：
     - 目标 fixture 是否在当前 USD/fixture 集合中存在。
     - 位姿/距离/布局是否在合理范围内（避免完全非法场景）。

---

## 二、目标架构：三个抽象层

### 2.1 USD / Fixture 层（现有）

- KitchenArena 加载 floorplan USD（或用户指定的 local USD）。
- `parse_fixtures(stage, ...)` 从 stage 中解析 fixture prim，构建 `Fixture` 对象。
- 插入式随机化方案在此层对 prim pose 做变换。

### 2.2 Fixture-Pose 结构层（新增的统一中间表示）

为方便在 BDDL 与 USD 之间转换，抽象出一层**与具体表示无关的中间结构**：

```python
class FixturePoseSpec:
    name: str                 # fixture 名称（与 parse_fixtures 中一致）
    position: list[float]     # [x, y, z]
    euler_xyz: list[float]    # [rx, ry, rz] 弧度或角度
    # 预留空间：参考对象或逻辑约束（如“left_of sink_1 0.5”）
    relations: list[dict]     # e.g. {\"type\": \"left_of\", \"target\": \"sink_1\", \"distance\": 0.5}
```

这层可以由：
- **USD -> FixturePoseSpec 集合**（从 prim attr 中读取）；  
- **BDDL -> FixturePoseSpec 集合**（从 BDDL 约束中推导数值）；  
- **LLM -> FixturePoseSpec 集合**（用户自然语言 + LLM 直接生成数值/关系）；  
再统一写回到：
- **FixturePoseSpec 集合 -> USD**（更新 prim pose）；  
- **FixturePoseSpec 集合 -> BDDL**（更新/生成 BDDL problem）。

### 2.3 BDDL / BDDL-扩展层

标准 BDDL 主要包含：
- `:objects`：对象/fixture 名称与类型；
- `:init`：初始逻辑状态（relation 类谓词，如 `inroom`, `ontop` 等）；
- `:goal`：目标条件。

要表示 fixture pose，可以有两种思路：

1. **逻辑式相对关系 + 由采样器决定具体 pose**  
   - 如 `(leftof fridge_1 sink_1)` `(dist fridge_1 sink_1 0.5)`；  
   - 需要类似 iGibson 的采样模块，根据逻辑关系采样几何 pose。

2. **扩展 section 表达绝对 pose**（推荐，便于复现）  
   - 新增一个 BDDL 扩展段，如：

```lisp
(:fixture-poses
  (fridge_1 0.5 1.2 0.0 0 0 90)
  (sink_1   0.0 0.0 0.0 0 0 0)
)
```

其中每行 `(name x y z rx ry rz)`，旋转用角度或弧度均可，解析时统一转换。  \
这部分可以看作是 **“BDDL 的实现细节扩展”**，与原有 `:init` 逻辑共存：
- LLM 可以生成/修改这段；
- 系统在加载场景时优先使用 `:fixture-poses` 中的具体 pose；
- 若不存在该段，则退回当前“配置/随机化”方案。

---

## 三、升级方案：在插入式方案上增加 BDDL 流

### 3.1 现有插入式方案回顾（简述）

- 插入位置：`LwScene._setup_kitchen_arena` 中，`KitchenArena` 加载完 floorplan stage 后，在 `self.fixtures = parse_fixtures(...)` 之前。  
- 当前行为：若有 `fixture_randomization` 配置，则调用 `apply_fixture_randomization(stage, config, seed, context)`，随机修改 fixture prim pose。

### 3.2 新增 BDDL 相关流程（不替换，仅扩展）

在同一个插入点，按照以下优先级执行：

1. **如果存在 BDDL 文件 / BDDL 内容（来自用户或 LLM 生成）**：  
   - 解析 BDDL，读出 `:fixture-poses`（如有），或解析逻辑约束并通过几何/搜索求解 fixture pose；  
   - 填充 `FixturePoseSpec` 列表；  
   - 将 `FixturePoseSpec` 应用到 stage（更新 prim pose）；  
   - 若配置中还启用了 `fixture_randomization`，可以选择：  
     - **模式 A**：完全覆盖（BDDL 决定一切，关闭随机）；  
     - **模式 B**：在 BDDL pose 的基础上附加小扰动（如仅加少量噪声），再写回 BDDL（可选）。

2. **如果不存在 BDDL 信息，但有 fixture_randomization 配置**：  
   - 执行当前随机化逻辑（或改写为通过 `FixturePoseSpec` 中间层实现）。  
   - 随后将最终 pose 导出为 BDDL（见 3.4），提供“从配置/随机 -> BDDL”的能力。

3. **若两者都没有**：  
   - 保持原有行为：直接按 floorplan USD 中的默认 pose 解析 fixture。

### 3.3 插入点中的伪代码示意

以 `LwScene._setup_kitchen_arena` 为例（伪代码）：

```python
def _setup_kitchen_arena(self, orchestrator):
    self.lw_benchhub_arena = KitchenArena(...)
    self.scene_usd_path = self.lw_benchhub_arena.usd_path
    stage = self.lw_benchhub_arena.stage

    # 1) 如果有 BDDL：优先按 BDDL 定义 fixture pose
    bddl_spec = load_or_none(self.context.bddl_path_or_text)
    if bddl_spec is not None:
        fx_pose_specs = BDDLFixtureBridge.bddl_to_fixture_poses(bddl_spec, stage)
        FixturePoseBridge.apply_fixture_poses_to_stage(stage, fx_pose_specs)
        # 可选：在 context 中记住此次使用的 BDDL spec

    # 2) 若无 BDDL，但有 fixture_randomization：应用现有随机逻辑
    elif self.context.fixture_randomization and self.context.fixture_randomization.get(\"enabled\"):
        from lw_benchhub.core.randomization import apply_fixture_randomization
        apply_fixture_randomization(stage, self.context.fixture_randomization, seed=self.context.seed or 0,
                                    context={\"scene_name\": self.scene_name})

    # 3) 无 BDDL、无随机：保持现状

    # 最终：解析 fixture 对象
    self.fixtures = parse_fixtures(stage, self.context.num_envs, self.context.seed, self.context.device)
```

其中 `BDDLFixtureBridge` 与 `FixturePoseBridge` 是下一节描述的新模块。

### 3.4 运行结束后导出 BDDL（用于复现）

在合适的时机（例如 teleop 结束或 `flush_recorder_manager` 时）：

1. 从当前环境中的 fixture controller（`self.scene.fixtures` 或 orchestrator.fixture_refs）收集最新 pose：  
   - 对每个 fixture：读 `_pos` / `_rot`（或直接从 USD stage 读 prim pose），构建 `FixturePoseSpec`。  
2. 调用 `BDDLFixtureBridge.fixture_poses_to_bddl(fx_pose_specs, existing_bddl_spec or None)` 生成/更新 BDDL：  
   - 若已有 BDDL：仅更新 `:fixture-poses` 段；  
   - 若没有：创建一个含最小结构的 problem（`:objects` 中只需 fixture/agent、`:init` 可保持空或最小语义），加上 `:fixture-poses`。  
3. 将 BDDL 文本保存为：
   - 与 dataset 同名的 `.bddl` 文件；或  
   - 一个独立的 `scene_<task>_<layout>_<timestamp>.bddl` 文件。

下次使用时，只需在配置中指定 `bddl_path` 或通过 LLM/API 选取某个 BDDL 文件，即可按 3.3 所述流程，在 fixture 解析前重新应用其 pose，从而**复现场景**。

---

## 四、关键模块设计

### 4.1 FixturePoseBridge（USD <-> FixturePoseSpec）

**文件建议**：`lw_benchhub/core/bridges/fixture_pose_bridge.py`

- **接口**：

```python
class FixturePoseBridge:
    @staticmethod
    def stage_to_fixture_poses(stage) -> list[FixturePoseSpec]:
        ...

    @staticmethod
    def apply_fixture_poses_to_stage(stage, specs: list[FixturePoseSpec]) -> None:
        ...
```

实现要点：
- 使用 `usd_utils.OpenUsd.get_child_xform_infos(root_prim)` 找到 fixture prim，与 `parse_fixtures` 的约定一致；
- 从 prim 的 `xformOp:translate`、`xformOp:rotateXYZ` 读取 pose，填充 `FixturePoseSpec`；
- 写回时操作对应 prim 的两个 attribute，保持与随机化模块写法一致。

### 4.2 BDDLFixtureBridge（BDDL <-> FixturePoseSpec）

**文件建议**：`lw_benchhub/core/bridges/bddl_fixture_bridge.py`

- **接口**：

```python
class BDDLFixtureBridge:
    @staticmethod
    def parse_bddl(text: str) -> BDDLSpec:
        ...

    @staticmethod
    def bddl_to_fixture_poses(spec: BDDLSpec, stage) -> list[FixturePoseSpec]:
        ...

    @staticmethod
    def fixture_poses_to_bddl(specs: list[FixturePoseSpec], base_spec: BDDLSpec | None) -> str:
        ...
```

实现要点：
- `BDDLSpec` 可以是简单的 dataclass，记录：
  - problem 名、domain 名；
  - `objects` 列表；
  - `init` 谓词列表；
  - `goal` 表达式；
  - **fixture_poses**：解析自 `(:fixture-poses ...)`；
- `bddl_to_fixture_poses`：
  - 若存在 `fixture_poses` 列表，则直接转为 `FixturePoseSpec`；  
  - 若只有相对关系（如 `leftof` 等），则可选实现几何求解器（第一版可仅支持绝对 pose 形式）。
- `fixture_poses_to_bddl`：
  - 若 `base_spec` 存在：复制原内容，仅替换/插入 `:fixture-poses` 段；  
  - 若不存在：构造一个最小 BDDL problem，并附带 `:fixture-poses`。

### 4.3 LLM 交互层（自然语言 -> BDDL）

**这层不入核心仿真逻辑，只作为上游服务/脚本**，建议独立于仓库主流程，例如：`scripts/scene_gen/llm_bddl_generator.py`。

基本流程：

1. 收集环境上下文：  
   - 当前 floorplan/scene 名；  
   - 通过 `FixturePoseBridge.stage_to_fixture_poses` 获得当前 fixture 列表及 pose；  
   - 用户可选择的 fixture（如 `fridge`, `sink`, `counter` 等）。

2. 用户输入自然语言：  
   - 例如：“冰箱放在水槽左边 0.5 米，贴着墙，保持其他 fixture 不动。”  

3. 将上下文 + 自然语言 prompt 给 LLM，约束输出格式：  

```json
{
  "fixture_poses": [
    {"name": "fridge_1", "position": [x, y, z], "euler_xyz": [0, 0, rz]},
    {"name": "sink_1", "keep_original": true}
  ],
  "bddl_snippet": "(define ... (:fixture-poses ...))"
}
```

4. 校验输出：  
   - `name` 是否为当前 stage 中存在的 fixture；  
   - 距离/位置是否在场景 AABB 范围内；  
   - 必要时做几何/碰撞粗过滤，避免明显非法布局。

5. 将 `fixture_poses` 写回 FixturePoseSpec 列表，通过 `FixturePoseBridge.apply_fixture_poses_to_stage` 应用到 stage。  
6. 同步更新/生成 BDDL（`fixture_poses_to_bddl`），保存到磁盘（便于后续复现）。

这样，LLM 只与**BDDL + FixturePoseSpec** 打交道，不直接操作 USD 或仿真器；核心仿真流程仍由现有代码与插入点接管。

---

## 五、与现有插入式方案的关系与渐进迁移

1. **短期（当前）**  
   - 保持 `fixture_randomization`（配置驱动）的随机化逻辑；  
   - 新增 FixturePoseBridge、BDDLFixtureBridge，但暂时只在 teleop 脚本或离线工具中使用（导出 BDDL 以便检查）。

2. **中期（引入 LLM & BDDL）**  
   - 在 `LwScene._setup_kitchen_arena` 插入 BDDL 流（如 3.3）；  
   - 提供一个独立的 `scene_gen` 脚本，允许：
     - 读入 floorplan + 当前配置；  
     - 让用户用自然语言描述若干场景变体；  
     - LLM 输出 BDDL + FixturePoseSpec；  
     - 生成/保存一批 `.bddl` 文件。

3. **长期（BDDL 作为主场景源）**  
   - 配置中直接指定 `bddl_path`，场景构建流程优先从 BDDL 设置 fixture pose，再根据 task/objects 等内容做后续采样：  
     - teleop / RL / policy 脚本只需知道“加载这个 BDDL 对应的场景”；  
     - fixture_randomization 可作为“基于 BDDL 的细粒度扰动”存在（例如训练时在 BDDL pose 上加轻微噪声）。

---

## 六、总结

- 在原有“插入式 fixture 位姿随机化”基础上，我们引入了一个轻量但可扩展的 **LLM + BDDL 方案**：  
  - 新增 **FixturePoseSpec 中间表示**，统一 USD/Fixture 与 BDDL 之间的转换；  
  - 在 `LwScene._setup_kitchen_arena` 的同一插入点，根据是否有 BDDL/配置决定如何设置 fixture pose；  
  - 借助 LLM 将自然语言需求自动转成 BDDL/FixturePoseSpec，再通过桥接模块落回仿真场景；  
  - 将最终布局导出为 BDDL，以支持长期可复现的“语义 + 几何”场景定义。
- 整体架构是**渐进式、向后兼容**的：即使完全不使用 LLM/BDDL，现有配置式/随机式方案也继续工作；而一旦接入 LLM/BDDL，也只是在 fixture 解析之前动一小段逻辑，不会破坏后续 object 流程与仿真接口。 

