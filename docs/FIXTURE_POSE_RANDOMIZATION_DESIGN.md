# Fixture 位姿泛化方案：设计与实现（快捷插入、仅位姿）

本文档基于 `python ./lw_benchhub/scripts/teleop/teleop_main.py --task_config pandaomron` 测试用例，给出**仅对 USD 中 fixture 位姿做随机化**的完整分析与可插拔实现方案。材质、区域/杂物等仅保留接口，便于后期扩展。

---

## 一、流程分析

### 1.1 测试用例入口

- 命令：`python ./lw_benchhub/scripts/teleop/teleop_main.py --task_config pandaomron`
- `config_loader.load("pandaomron")` 合并 `pandaomron.yml` 与 `teleop_base.yml`，得到：
  - `task`: OpenDishwasher
  - `layout`: robocasakitchen-4-2（pandaomron 中覆盖）
  - `scene_backend` / `task_backend`: robocasa
  - 以及 `robot`、`seed` 等
- `create_env_config()` 被调用时未传 `scene_name`，因此使用 `args_cli.layout`（即 `robocasakitchen-4-2`）作为场景名。

### 1.2 环境与场景构建链

1. **parse_env_cfg**（`lw_benchhub/utils/env.py`）  
   - 使用 `scene_name = args_cli.layout`（如 `robocasakitchen-4-2`）。  
   - `get_scene_type(scene_name)` → 取首段并首字母大写，得到 `"Robocasakitchen"`。  
   - 从 registry 加载 scene/robot/task 配置，构造 `IsaacLabArenaEnvironment`，再经 `LwEnvBuilder.build_registered()` 得到 `env_cfg`。

2. **orchestrate()**（`isaaclab_arena` + `LwBaseOrchestrator`）  
   - 调用 `scene.setup_env_config(self)`，对当前仓库即 **LwScene.setup_env_config(orchestrator)**。

3. **LwScene.setup_env_config**（`lw_benchhub/core/scenes/kitchen/kitchen.py`）  
   - 先调用 **`_setup_kitchen_arena(orchestrator)`**：  
     - 实例化 **KitchenArena**：`load_floorplan()` 获取/下载 USD 路径，`self.stage = usd.get_stage(self.usd_path)`，并根据 `enable_fixtures` / `movable_fixtures` 可能改写 USD。  
     - `self.scene_usd_path = self.lw_benchhub_arena.usd_path`。  
     - **`self.fixtures = parse_fixtures(self.lw_benchhub_arena.stage, ...)`**：从 stage 解析所有 fixture，得到 `{name: Fixture}`。  
   - 随后：`get_fixture_cfgs(self)`、`usd.get_fixture_placements(stage, fixture_cfgs)`、`Background(usd_path=scene_usd_path)` 加入 assets。

4. **Fixture 与 USD 位姿**  
   - `parse_fixtures` 中：`root_prim = stage.GetPseudoRoot().GetChildren()[0]`，对 root 的直接子 Xform 遍历，跳过 `Wall_obj`/`Floor_obj`，对有 `size` 的 prim 按 `type` 构造 `FIXTURES[type](name, prim, ...)`。  
   - **Fixture.__init__**（`lw_benchhub/core/models/fixtures/fixture.py`）从 prim 读取：  
     - `self._pos = prim.GetAttribute("xformOp:translate").Get()`  
     - `self._rot` 来自 `prim.GetAttribute("xformOp:rotateXYZ").Get()`（或传入的 `rot`）。  
   - 因此：**只要在 `parse_fixtures` 之前修改 stage 上对应 prim 的 `xformOp:translate` 与 `xformOp:rotateXYZ`，后续对象加载与配置输出到仿真器会自然使用新位姿，无需改其它逻辑。**

### 1.3 插入点结论

- **唯一插入点**：在 **LwScene._setup_kitchen_arena** 中，在  
  `self.lw_benchhub_arena = KitchenArena(...)` 与  
  `self.fixtures = parse_fixtures(...)`  
  **之间**，对 `self.lw_benchhub_arena.stage` 上的 fixture 根 prim 做位姿随机化。  
- **不修改**：  
  - 其它业务逻辑（object 加载、placement、recorder、仿真器配置导出）；  
  - 现有 fixture 类型、task、robot 逻辑。  
- **配置**：通过 task/teleop 的 YAML 增加 `fixture_randomization` 段，由 context 或 scene 读取；若未配置或未启用则保持当前行为。

---

## 二、配置设计（仅位姿 + 预留接口）

当前只实现**位姿**相关项；材质、区域/杂物等仅保留配置键与接口，便于后期追加。

```yaml
# 在 pandaomron.yml 或 teleop_base.yml 中增加（示例）
fixture_randomization:
  enabled: true
  # ---------- 当前实现：位姿 ----------
  random_fixture_translate_z: 0.02    # 米，Z 方向随机偏移范围 [0, value]
  random_fixture_translate_xy: [0.03, 0.03]  # [x, y] 米，均匀 [-v, v]
  random_fixture_rotation_z: 0.05      # 弧度，绕 Z 轴随机旋转 [-v, v]
  exclude_fixture_names: []           # 不参与位姿随机的 fixture 名称（如 ["room"]）
  # ---------- 预留：材质（后期实现） ----------
  # random_background_material: false
  # clean_background_rate: 0.0
  # ---------- 预留：区域/杂物（后期实现） ----------
  # clutter:
  #   enabled: false
  #   count: [5, 15]
  # reserved_areas: []
```

- **enabled**: 为 `true` 且存在 `fixture_randomization` 时才执行随机化。  
- **exclude_fixture_names**: 与 `parse_fixtures` 中跳过 Wall/Floor 的约定一致，可再排除如 `room` 等不希望对位姿改动的 fixture。  
- 材质、clutter 等仅保留注释中的键，不在当前实现里使用。

---

## 三、完整代码改动

以下为「不直接改仓库逻辑」的完整代码方案：新增模块 + 最小侵入的 scene 与 config 接入。

### 3.1 新增：Fixture 随机化模块（仅位姿 + 预留接口）

**文件**：`lw_benchhub/core/randomization/fixture_randomizer.py`

```python
# Copyright 2025 Lightwheel Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and limitations under the License.

"""
Fixture pose randomization for lw_benchhub (plug-in style).
Only modifies xformOp:translate and xformOp:rotateXYZ on fixture root prims.
Material / region / clutter interfaces are reserved for future use.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from pxr import Gf, UsdGeom

from lw_benchhub.utils.usd_utils import OpenUsd as usd


# ---------- Reserved for future: material / clutter ----------
def apply_material_randomization(stage, config: dict, seed: int, context: dict) -> None:
    """Reserved. Apply material/background randomization to the stage."""
    pass


def apply_reserved_areas_or_clutter(stage, config: dict, seed: int, context: dict) -> None:
    """Reserved. Apply reserved areas or clutter layout (e.g. prohibited zones)."""
    pass


# ---------- Pose randomization (current implementation) ----------


def _get_fixture_root_prim(stage):
    """Same convention as parse_fixtures: first child of PseudoRoot."""
    pseudo = stage.GetPseudoRoot()
    children = pseudo.GetChildren()
    if not children:
        return None
    return children[0]


def _collect_fixture_xform_prims(root_prim, exclude_names: list[str] | None = None):
    """
    Collect direct Xform children that are treated as fixtures (same logic as parse_fixtures).
    Skips Wall_obj, Floor_obj; requires non-empty 'size' attribute.
    """
    exclude_names = set(exclude_names or [])
    from lw_benchhub.utils.usd_utils import OpenUsd as u

    infos = u.get_child_xform_infos(root_prim)
    prims = []
    for info in infos:
        name = info["name"]
        if name in exclude_names:
            continue
        if info["type"] == "Wall_obj" or info["type"] == "Floor_obj":
            continue
        prim = info["prim"]
        size_attr = prim.GetAttribute("size")
        if not size_attr:
            continue
        try:
            size_val = size_attr.Get()
            if size_val is None or (hasattr(np, "fromstring") and np.fromstring(size_val, sep=",").size == 0):
                continue
        except Exception:
            continue
        prims.append(prim)
    return prims


def apply_fixture_pose_randomization(
    stage,
    config: dict,
    seed: int,
    context: dict | None = None,
) -> None:
    """
    Apply pose-only randomization to fixture root prims on the given stage.
    Modifies xformOp:translate and xformOp:rotateXYZ in place.
    """
    rng = np.random.default_rng(seed)
    context = context or {}

    translate_z = config.get("random_fixture_translate_z") or 0.0
    translate_xy = config.get("random_fixture_translate_xy")
    if translate_xy is None:
        translate_xy = [0.0, 0.0]
    if isinstance(translate_xy, (int, float)):
        translate_xy = [float(translate_xy), float(translate_xy)]
    rotation_z = config.get("random_fixture_rotation_z") or 0.0
    exclude_names = config.get("exclude_fixture_names") or []

    root_prim = _get_fixture_root_prim(stage)
    if root_prim is None:
        return
    fixture_prims = _collect_fixture_xform_prims(root_prim, exclude_names=exclude_names)

    for prim in fixture_prims:
        if not prim.HasAttribute("xformOp:translate") or not prim.HasAttribute("xformOp:rotateXYZ"):
            continue
        xformable = UsdGeom.Xformable(prim)
        ops = xformable.GetOrderedXformOps()
        translate_op = None
        rotate_op = None
        for op in ops:
            if op.GetOpType() == UsdGeom.XformOp.TypeTranslate:
                translate_op = op
            elif op.GetOpType() == UsdGeom.XformOp.TypeRotateXYZ:
                rotate_op = op

        if translate_op is None or rotate_op is None:
            continue

        t = list(translate_op.Get())
        r_deg = list(rotate_op.Get())

        # Random translation
        if translate_z > 0:
            t[2] += float(rng.uniform(0, translate_z))
        if translate_xy[0] != 0 or translate_xy[1] != 0:
            t[0] += float(rng.uniform(-translate_xy[0], translate_xy[0]))
            t[1] += float(rng.uniform(-translate_xy[1], translate_xy[1]))

        # Random rotation around Z only
        if rotation_z != 0:
            delta_rad = float(rng.uniform(-rotation_z, rotation_z))
            r_deg[2] += math.degrees(delta_rad)

        translate_op.Set(Gf.Vec3f(t[0], t[1], t[2]))
        rotate_op.Set(Gf.Vec3f(r_deg[0], r_deg[1], r_deg[2]))


def apply(
    stage,
    config: dict,
    seed: int,
    context: dict | None = None,
) -> None:
    """
    Main entry: apply all enabled fixture randomization.
    Currently only pose is implemented; material and region/clutter are no-ops.
    """
    if not config.get("enabled", False):
        return
    context = context or {}

    apply_fixture_pose_randomization(stage, config, seed, context)
    # Reserved for future:
    # if config.get("random_background_material"):
    #     apply_material_randomization(stage, config, seed, context)
    # if config.get("clutter", {}).get("enabled"):
    #     apply_reserved_areas_or_clutter(stage, config, seed, context)
```

### 3.2 新增：randomization 包初始化

**文件**：`lw_benchhub/core/randomization/__init__.py`

```python
# Copyright 2025 Lightwheel Team
# SPDX-License-Identifier: Apache-2.0

from .fixture_randomizer import apply as apply_fixture_randomization
from .fixture_randomizer import apply_fixture_pose_randomization

__all__ = [
    "apply_fixture_randomization",
    "apply_fixture_pose_randomization",
]
```

### 3.3 修改：LwScene 中插入调用（唯一对现有逻辑的改动）

**文件**：`lw_benchhub/core/scenes/kitchen/kitchen.py`

在 `_setup_kitchen_arena` 中，在 `self.scene_usd_path = self.lw_benchhub_arena.usd_path` 之后、`self.fixtures = parse_fixtures(...)` 之前插入对 FixtureRandomizer 的调用。

**原代码片段**（约 117–131 行）：

```python
def _setup_kitchen_arena(self, orchestrator):
    self.lw_benchhub_arena = KitchenArena(
        layout_id=self.layout_id,
        style_id=self.style_id,
        floorplan_version=self.floorplan_version,
        exclude_layouts=orchestrator.task.exclude_layouts,
        enable_fixtures=orchestrator.task.enable_fixtures,
        movable_fixtures=orchestrator.task.movable_fixtures,
        scene_type=self.scene_type,
        local_scene_path=self.local_scene_path,
    )
    self.scene_usd_path = self.lw_benchhub_arena.usd_path
    self.fixtures = parse_fixtures(self.lw_benchhub_arena.stage, self.context.num_envs, self.context.seed, self.context.device)
```

**修改为**：

```python
def _setup_kitchen_arena(self, orchestrator):
    self.lw_benchhub_arena = KitchenArena(
        layout_id=self.layout_id,
        style_id=self.style_id,
        floorplan_version=self.floorplan_version,
        exclude_layouts=orchestrator.task.exclude_layouts,
        enable_fixtures=orchestrator.task.enable_fixtures,
        movable_fixtures=orchestrator.task.movable_fixtures,
        scene_type=self.scene_type,
        local_scene_path=self.local_scene_path,
    )
    self.scene_usd_path = self.lw_benchhub_arena.usd_path

    # Fixture pose randomization (plug-in): only modifies fixture prim poses on stage
    fixture_randomization = getattr(self.context, "fixture_randomization", None)
    if fixture_randomization and fixture_randomization.get("enabled"):
        from lw_benchhub.core.randomization import apply_fixture_randomization
        seed = self.context.seed if self.context.seed is not None else 0
        apply_fixture_randomization(
            self.lw_benchhub_arena.stage,
            fixture_randomization,
            seed=seed,
            context={"scene_name": self.scene_name},
        )

    self.fixtures = parse_fixtures(self.lw_benchhub_arena.stage, self.context.num_envs, self.context.seed, self.context.device)
```

这样：  
- 仅当配置中存在并启用 `fixture_randomization` 时才执行；  
- 只改 stage 上 fixture 的位姿，不改变 object 加载、placement、配置导出等后续流程。

### 3.4 修改：parse_env_cfg 中把 fixture_randomization 写入 context

**文件**：`lw_benchhub/utils/env.py`

在 `parse_env_cfg` 内，对 `context` 赋值的段落中（在 `for k, v in kwargs.items(): setattr(context, k, v)` 之前或之后均可）增加对 `fixture_randomization` 的传递，使 LwScene 能从 `self.context.fixture_randomization` 读到配置。

在 `context.replay_cfgs = replay_cfgs` 与 `if replay_cfgs:` 之间增加：

```python
    context.replay_cfgs = replay_cfgs
    context.fixture_randomization = getattr(kwargs.get("fixture_randomization"), "__dict__", None) or kwargs.get("fixture_randomization")
    if replay_cfgs:
```

若 `kwargs["fixture_randomization"]` 来自 YAML，通常是 dict，则更稳妥的写法是：

```python
    context.replay_cfgs = replay_cfgs
    context.fixture_randomization = kwargs.get("fixture_randomization")
    if replay_cfgs:
```

`parse_env_cfg` 的 `kwargs` 来自 `create_env_config` 中的 `vars(args_cli)`，YAML 合并后若包含 `fixture_randomization`，该键会进入 `kwargs` 并在 `for k, v in kwargs.items(): setattr(context, k, v)` 时写入 `context`。为不依赖遍历顺序，**建议在 parse_env_cfg 中显式赋值一次**。

### 3.5 teleop_main 与 create_env_config 的传参

`create_env_config` 中调用 `parse_env_cfg(..., **kwargs)` 时，`kwargs` 来自 `vars(args_cli)`（见 teleop_main 中 `args_cli.__dict__.update(yaml_args.__dict__)`）。因此只要在 `pandaomron.yml`（或 teleop_base）里写了 `fixture_randomization`，`args_cli.fixture_randomization` 就会存在，并在 `parse_env_cfg(..., **kwargs)` 里被传入。  
**teleop_main.py 无需改**；只需在 YAML 中增加 `fixture_randomization` 段，并在 parse_env_cfg 中把 `kwargs.get("fixture_randomization")` 赋给 `context.fixture_randomization`（如上节）。

### 3.6 parse_env_cfg 的显式赋值（推荐）

**文件**：`lw_benchhub/utils/env.py`

在 `context.extra_params = kwargs` 下一行添加：

```python
    context.extra_params = kwargs
    context.fixture_randomization = kwargs.get("fixture_randomization")
```

这样无需依赖 `for k, v in kwargs.items()` 的遍历顺序，LwScene 一定能从 `self.context.fixture_randomization` 读到配置。

---

## 四、配置示例（YAML）

**文件**：`configs/data_collection/teleop/pandaomron.yml`（在现有内容下追加或合并）

```yaml
_base_:
  - teleop_base
device: cuda:0
record: false
task: OpenDishwasher
layout: robocasakitchen-4-2
for_rl: false
variant: Visual

# Fixture pose randomization (optional)
fixture_randomization:
  enabled: true
  random_fixture_translate_z: 0.02
  random_fixture_translate_xy: [0.03, 0.03]
  random_fixture_rotation_z: 0.05
  exclude_fixture_names: []
  # Reserved for future:
  # random_background_material: false
  # clean_background_rate: 0.0
  # clutter: { enabled: false }
```

关闭随机化时设 `enabled: false` 或删除/注释 `fixture_randomization` 段即可。

---

## 五、小结与约束

- **插入点**：仅在 **LwScene._setup_kitchen_arena** 中，在 KitchenArena 创建并得到 `stage` 之后、**parse_fixtures 之前** 调用 `apply_fixture_randomization(stage, config, seed, context)`。  
- **当前实现**：只修改 fixture 根 prim 的 **xformOp:translate** 与 **xformOp:rotateXYZ**（Z 平移、XY 平移、绕 Z 旋转），与现有 Fixture 读取逻辑一致，不影响后续 object 加载与配置输出到仿真器。  
- **预留**：材质、区域/杂物等仅在配置和 `fixture_randomizer.py` 中保留接口（`apply_material_randomization`、`apply_reserved_areas_or_clutter` 及注释掉的配置键），便于后期在不改动本插入方案的前提下扩展。

按上述步骤新增 `core/randomization` 模块、修改 LwScene 与 parse_env_cfg、并在 YAML 中增加 `fixture_randomization` 后，即可用 `python ./lw_benchhub/scripts/teleop/teleop_main.py --task_config pandaomron` 测试 fixture 位姿泛化，且不改变其它逻辑与 object/配置输出。
