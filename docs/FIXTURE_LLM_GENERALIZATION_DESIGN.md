## RoboTwin 风格的 Fixture 泛化与 LLM 指令方案（仅位姿，插拔式）

本文在 `FIXTURE_POSE_RANDOMIZATION_DESIGN.md` 与 `LLM_BDDL_SCENE_GENERATION_DESIGN.md` 的基础上，进一步聚焦到：

- **仅对场景中 fixture 的位姿做泛化**（平移 + 旋转），其它属性只保留接口；
- **不改动现有主流程逻辑**，以“快捷插入”的方式接入；
- **结合 RoboTwin 的随机种子 + 数值区间**思路，实现快速批量生成可复现场景；
- **引入 LLM 支持自然语言泛化指令**，如：
  - “希望让冰箱离桌子远一点”
  - “构建 10 个不同冰箱位置的场景”
- **场景可以复现**：本地持久化只存“相对基础场景的 fixture 位姿修改信息”，再次加载时由“基础场景 + 修改信息”重建。

---

## 一、设计目标与约束

- **仅关注 fixture 位姿**  
  - fixture 的类型、几何、交互逻辑等全部沿用现有实现；  
  - 只通过修改 USD 中 fixture prim 的 `xformOp:translate` 与 `xformOp:rotateXYZ` 来实现变化。

- **最小侵入，保持可插拔**  
  - 插入点与 `FIXTURE_POSE_RANDOMIZATION_DESIGN.md` 一致：  
    在 `LwScene._setup_kitchen_arena` 中，`KitchenArena` 加载好 USD 后、`parse_fixtures(...)` 之前。  
  - 不修改 teleop / RL / policy / recorder / metrics 等模块，只在“场景构建初期”插入逻辑。

- **RoboTwin 风格的泛化控制**  
  - 使用 **随机数种子 + 数值区间** 控制 fixture 位姿扰动，保证：
    - 相同 seed + 配置 ⇒ 完全复现实验；
    - 不同 seed ⇒ 生成一批多样化场景。

- **LLM 自然语言指令泛化**  
  - 支持用户以中文/英文描述想要的变化，由 LLM 转成结构化约束或显式位姿；
  - 举例：
    - “让冰箱离桌子远一点” ⇒ 冰箱相对桌子距离放大 1.5 倍，方向保持不变；
    - “构建 10 个不同冰箱位置的场景” ⇒ 以冰箱为目标 fixture，采样 10 个满足碰撞/约束的位姿，生成 10 个可复现的场景变体。

- **修改信息最小化存储**  
  - 引入“**基础场景 + fixture 修改增量**”思想：
    - 基础场景：通过 `layout` / `style` / `floorplan_version` 唯一定位；
    - 修改信息：只记录被改动 fixture 的新位姿，未提及的 fixture 默认沿用基础场景；
  - 存储格式尽量简洁（JSON/YAML 或 BDDL 扩展），便于后续脚本和工具使用。

---

## 二、整体架构与数据流

从宏观上，架构由三条互相关联的链路构成：

1. **基础随机泛化链路（RoboTwin 风格）**
   - **输入**：基础场景 USD + 随机配置（数值区间）+ 随机种子；
   - **输出**：一组 fixture 的新位姿（`FixturePoseSpec` 列表），以及对应的“增量场景描述”文件；
   - **用途**：快速、大量生成可复现的场景变体。

2. **LLM 指令泛化链路**
   - **输入**：基础场景信息 + 当前（或候选）fixture 位姿 + 用户自然语言指令；
   - **中间**：LLM 将自然语言解析为一系列 `FixtureEditCommand`；
   - **输出**：新的 `FixturePoseSpec` 集合 + 对应增量场景描述。

3. **增量场景重建链路**
   - **输入**：基础场景配置 + 某个增量场景描述文件（只含修改的 fixture 位姿）；
   - **过程**：在 `parse_fixtures` 之前应用这些位姿修改；
   - **输出**：USD stage + fixture 集合，与生成时完全一致（可复现）。

### 2.1 关键数据结构

#### 2.1.1 FixturePoseSpec（中间表示，沿用 & 扩展）

```python
class FixturePoseSpec:
    name: str              # fixture 名称，与 parse_fixtures 一致
    position: list[float]  # [x, y, z]
    euler_xyz: list[float] # [rx, ry, rz]，以度或弧度统一约定
    # 可选：保留相对关系，方便 LLM 表达和后端几何推理
    relations: list[dict]  # e.g. {"type": "farther_from", "target": "table_1", "factor": 1.5}
```

`FixturePoseSpec` 是 **USD / BDDL / LLM 之间的统一桥梁**：

- RoboTwin 风格随机化：根据数值区间 + seed 直接输出一组 `FixturePoseSpec`；
- LLM：将自然语言解析为 `FixtureEditCommand`，最终落成 `FixturePoseSpec`；
- BDDL 或 JSON 存储：以 `FixturePoseSpec` 为最小单元序列化到磁盘。

#### 2.1.2 FixtureEditCommand（LLM 输出的抽象指令）

```python
class FixtureEditCommand:
    target: str                 # fixture 名称，如 "fridge_1"
    mode: str                   # "relative_distance" | "absolute_pose" | "multiple_samples"
    reference: str | None       # 参考 fixture 名，如 "table_1"
    distance_factor: float | None   # 如 1.5 表示“远一点”倍数
    offset: list[float] | None      # 相对平移 [dx, dy, dz]
    rotation_delta: list[float] | None  # 旋转增量 [drx, dry, drz]
    num_samples: int | None         # 多场景构建时的数量，如 10
```

LLM 只需负责把自然语言转成这些 `FixtureEditCommand`，具体几何计算由本地逻辑完成（保证 determinism 和安全性）。

#### 2.1.3 SceneVariantSpec（增量场景描述）

为了“只存修改信息”，定义一个轻量的场景变体描述：

```yaml
base_scene:
  scene_name: robocasakitchen-4-2
  layout_id: 4
  style_id: 2
  floorplan_version: 1

meta:
  variant_id: fridge_farther_001
  seed: 42                 # 可选：当变化来自随机化时记下 seed
  source: llm | random | manual

fixture_overrides:
  - name: fridge_1
    position: [x, y, z]    # 绝对位姿
    euler_xyz: [0, 0, rz]
  # 若只改冰箱，其它 fixture 不出现在这里
```

特点：

- 未出现在 `fixture_overrides` 的 fixture，运行时直接使用基础 USD 中的默认位姿；
- 只要 **基础场景 USD 不变**，重复加载该 `SceneVariantSpec` 就能复现相同场景；
- `meta.seed` 可以与 RoboTwin 风格随机化对齐，为“从 seed 反推场景”保留可能。

---

## 三、RoboTwin 风格的 fixture 泛化设计

### 3.1 随机配置与种子机制

在现有 `fixture_randomization` 基础上，扩展为更贴近 RoboTwin 的控制方式：

```yaml
fixture_randomization:
  enabled: true
  target_fixtures: ["fridge_1"]     # 若为空则默认所有（除排除列表）
  exclude_fixture_names: []         # 与现有逻辑一致

  # 平移范围（米）
  translate_xy_range: [-0.5, 0.5]   # x, y 共享的对称区间
  translate_z_range: [0.0, 0.05]

  # 旋转范围（度或弧度，需统一）
  yaw_range: [-30, 30]

  # 多场景生成控制
  num_variants: 10                  # 构建 10 个不同的场景
  base_seed: 1000                   # 例如使用 base_seed + i 生成第 i 个变体
```

**生成策略**：

- 以 `(base_seed + variant_idx)` 初始化随机数发生器，保证：
  - 每个 `variant_idx` 对应一个唯一但可复现的场景；
  - 同一配置 + 同一 `variant_idx` ⇒ 始终得到一致结果。

- 对每个目标 fixture：
  - 在 `translate_xy_range` 内对 \([dx, dy]\) 进行均匀采样；
  - 在 `translate_z_range` 内对 \(dz\) 采样；
  - 在 `yaw_range` 内对旋转角度增量采样；
  - 组成新的 `position` 和 `euler_xyz`，填入 `FixturePoseSpec`。

### 3.2 增量场景生成与保存

对于配置中 `num_variants > 1` 的情况，推荐在一个离线脚本中完成批量生成，流程如下：

1. **加载基础场景**（与 teleop 使用相同配置）：
   - 按 layout/style/floorplan_version 加载 USD；
   - 不执行随机化，只保留默认 fixture pose。

2. 对于每个 `variant_idx in [0, num_variants)`：
   - 用 `base_seed + variant_idx` 初始化 RNG；
   - 按 3.1 的随机策略生成该变体的 `FixturePoseSpec` 列表；
   - 构建 `SceneVariantSpec`，填入：
     - `base_scene`：对应当前 USD 的元信息；
     - `meta.variant_id`：如 `fridge_random_000`；
     - `meta.seed`：`base_seed + variant_idx`；
     - `fixture_overrides`：只包含被改动的 fixture。
   - 将 `SceneVariantSpec` 存为本地 YAML/JSON：
     - 例如：`scene_variants/robocasakitchen-4-2/fridge/random/variant_000.yml`。

3. **运行时复现**：
   - 用户在配置中指定某个 `SceneVariantSpec` 路径；
   - 在 `LwScene._setup_kitchen_arena` 的插入点：
     - 先加载基础 USD；
     - 再加载对应 `SceneVariantSpec`，只对 `fixture_overrides` 中列出的 fixture 修改位姿；
     - 然后再调用 `parse_fixtures`。

这样，RoboTwin 风格的“seed + 范围”就转化为了一个 **可追溯且可重放的场景变体集合**。

---

## 四、LLM 自然语言指令泛化设计

LLM 的职责：**从自然语言解析结构化指令，再由本地逻辑转成确定性的位姿修改**。

### 4.1 典型指令 1：“让冰箱离桌子远一点”

期望行为：

- 找到目标 `fridge_1` 与参考 `table_1`；
- 计算它们在平面上的当前相对向量 \(\vec{v} = p_{\text{fridge}} - p_{\text{table}}\)；
- 对 `\vec{v}` 按某个系数 \(k > 1\) 放大，例如 1.5；
- 新位置为 \(p'_{\text{fridge}} = p_{\text{table}} + k \vec{v}\)；
- Z、高度和朝向可以保持不变或做轻微调整。

**LLM 生成示例（FixtureEditCommand）**：

```json
{
  "commands": [
    {
      "target": "fridge_1",
      "mode": "relative_distance",
      "reference": "table_1",
      "distance_factor": 1.5
    }
  ]
}
```

本地逻辑：

1. 从当前 stage 或 `FixturePoseSpec` 集合中读取 `fridge_1` 与 `table_1` 的位置；
2. 按上述公式计算新的 `position`；
3. 组装为新的 `FixturePoseSpec`，只覆盖 `fridge_1`；
4. 更新 stage prim 位姿；
5. 生成并保存一个新的 `SceneVariantSpec`：
   - 只包含对 `fridge_1` 的覆盖；
   - `meta.source = "llm"`，保留可追溯性；
   - 可选：记录原始自然语言描述。

### 4.2 典型指令 2：“构建 10 个不同冰箱位置的场景”

期望行为：

- 以当前场景为基础，只移动冰箱（或多步指令中指定的 fixture）；
- 生成 10 个不完全相同、且符合基础约束（不撞墙/不穿模）的位姿；
- 每一个对应一个可复现的场景变体文件。

**LLM 生成示例（FixtureEditCommand）**：

```json
{
  "commands": [
    {
      "target": "fridge_1",
      "mode": "multiple_samples",
      "num_samples": 10
    }
  ]
}
```

本地逻辑（几何与随机）：

1. 定义一个冰箱可移动区域（例如由室内边界或手工 AABB 决定），避免采样到完全非法位置；
2. 使用与 RoboTwin 风格类似的随机采样方式，在该区域内采样 10 个位置：
   - 尝试若干次，过滤掉与其它 fixture 的明显碰撞（可仅做粗碰撞，比如 AABB overlap）；
   - 若多次尝试失败，可以减小数量或放宽过滤。
3. 对于每个采样结果：
   - 构造一个 `FixturePoseSpec`（只包含 `fridge_1`）；
   - 构建一个专属的 `SceneVariantSpec` 并保存：
     - `variant_id` 可包含序号或哈希；
     - 可记录 `meta.seed` 或 `variant_idx` 方便回溯。

注意：LLM 只负责理解“10 个不同位置”这一意图，真正的采样与判定在本地进行，以保障可控性与稳定性。

### 4.3 Prompt 与协议建议

为了让 LLM 输出更稳定、易解析，推荐采用固定的输出协议，例如：

```json
{
  "commands": [
    {
      "target": "string",
      "mode": "relative_distance | absolute_pose | multiple_samples",
      "reference": "string or null",
      "distance_factor": "float or null",
      "offset": "[dx, dy, dz] or null",
      "rotation_delta": "[drx, dry, drz] or null",
      "num_samples": "int or null"
    }
  ]
}
```

并在 prompt 中明确：

- 所有 fixture 名称需从给定列表中选择，不允许虚构；
- 不确定时宁可拒答或要求用户指定，而不要编造目标；
- 数值范围建议与当前场景尺寸相匹配（例如厨房 5m 以内）。

---

## 五、增量场景加载与复现场景

### 5.1 插入点行为（设计层面，不修改现有代码）

在 `LwScene._setup_kitchen_arena` 相同插入点，逻辑期望如下（伪代码）：

```python
def _setup_kitchen_arena(self, orchestrator):
    self.lw_benchhub_arena = KitchenArena(...)
    self.scene_usd_path = self.lw_benchhub_arena.usd_path
    stage = self.lw_benchhub_arena.stage

    # Step 1: 若用户指定了某个 SceneVariantSpec，则优先按其覆盖 fixture 位姿
    if self.context.scene_variant_path is not None:
        variant = SceneVariantLoader.load(self.context.scene_variant_path)
        FixturePoseBridge.apply_variant_to_stage(stage, variant)

    # Step 2: 若无 variant 但配置中开启了 fixture_randomization（RoboTwin 风格），则应用随机化
    elif self.context.fixture_randomization and self.context.fixture_randomization.get("enabled"):
        apply_robo_twin_style_randomization(stage, self.context.fixture_randomization, self.context.seed)

    # Step 3: 若两者都没有，则按基础 USD 默认位姿

    # 最后再 parse_fixtures
    self.fixtures = parse_fixtures(stage, ...)
```

**注意**：上面是设计层面的伪代码，实际仓库中目前只存在 `fixture_randomization` 插入逻辑，本方案不直接改代码，而是给出如何扩展的完整思路。

### 5.2 SceneVariantLoader 与 FixturePoseBridge 职责划分

- **SceneVariantLoader**
  - 从 YAML/JSON 读取 `SceneVariantSpec`；
  - 做基础校验：`base_scene` 是否与当前场景匹配（如 scene_name/layout/style）；
  - 输出一个内部表示（如 `SceneVariant` dataclass）。

- **FixturePoseBridge**
  - 提供将 `SceneVariant` 应用到当前 stage 的函数：
    - 遍历 `fixture_overrides`；
    - 定位对应 prim；
    - 更新 `xformOp:translate` 和 `xformOp:rotateXYZ`。
  - 该 Bridge 与现有的 BDDL Fixture Bridge 可以共用 `FixturePoseSpec` 结构，区别只是一个来源于 BDDL，一个来源于增量 JSON。

---

## 六、与现有文档/方案的关系

- 与 `FIXTURE_POSE_RANDOMIZATION_DESIGN.md` 的关系：
  - 本文完全沿用其“插入点 + 仅改 fixture 位姿 + 配置驱动”的思路；
  - 在其之上增加：
    - **多场景批量生成（num_variants、base_seed）**；
    - **增量场景描述（SceneVariantSpec）**；
    - 将随机化结果持久化，方便后续复现和筛选。

- 与 `LLM_BDDL_SCENE_GENERATION_DESIGN.md` 的关系：
  - `LLM_BDDL_SCENE_GENERATION_DESIGN.md` 更偏向“**BDDL 作为统一语义-几何源**”；  
  - 本文则偏向工程上的“**fixture 位姿增量文件 + LLM 指令接口**”，更轻量：
    - 可以先通过 JSON/YAML 场景增量完成闭环；
    - 若未来需要统一进 BDDL，可以把 `SceneVariantSpec.fixture_overrides` 直接视为 `(:fixture-poses ...)` 的一个子集。

---

## 七、小结

- 本文在不修改现有核心逻辑的前提下，为 lw_benchhub 规划了一套 **RoboTwin 风格的 fixture 泛化 + LLM 指令泛化 + 增量场景存储与复现** 的完整方案：
  - 使用 `FixturePoseSpec` / `FixtureEditCommand` / `SceneVariantSpec` 构建统一抽象层；
  - 通过随机种子 + 数值区间控制，实现可复现的批量场景泛化；
  - 通过 LLM 将自然语言（如“冰箱离桌子远一点”“构建 10 个不同冰箱位置的场景”）转为结构化指令，再由本地逻辑稳健地落地为位姿调整；
  - 以增量场景描述文件的形式，只存被修改的 fixture 位姿，最大限度复用基础场景。
- 后续如需落地实现，只需在既有的插入点上添加对 `scene_variant_path` / LLM 工具链的读取与应用逻辑，即可让 lw_benchhub 中的 fixture 拥有与 RoboTwin 一致的泛化能力，同时具备自然语言友好的场景编辑体验。

