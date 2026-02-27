from __future__ import annotations

import os
import random
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from lw_benchhub.core.bridges.fixture_pose_bridge import FixturePoseSpec
from termcolor import colored


@dataclass
class BDDLSpec:
    """Minimal internal representation for BDDL we care about."""

    scene_meta: Dict[str, object] = field(default_factory=dict)
    fixture_poses: List[FixturePoseSpec] = field(default_factory=list)
    raw_text: str = ""


class BDDLFixtureBridge:
    """Bridge between BDDL text and FixturePoseSpec.

    This module intentionally implements a **very small** subset of BDDL:
    - It only looks for a custom (:fixture-poses ...) section.
    - Inside that section, each line is expected to be:
        (name x y z rx ry rz)
      where rotation is XYZ Euler angles in degrees.
    """

    @staticmethod
    def select_and_load_bddl(
        scene_meta: Dict[str, object],
        bddl_path: Optional[str] = None,
        bddl_dir: Optional[str] = None,
        bddl_mode: str = "first",
    ) -> Optional[str]:
        """Select a BDDL file according to config and return its text.

        Priority:
        1. If `bddl_path` is provided and exists, load it.
        2. Else if `bddl_dir` is provided, pick one file according to `bddl_mode`.
        3. Otherwise return None (no BDDL, fall back to original floorplan).
        """
        # Explicit file path wins.
        if bddl_path:
            abs_path = os.path.abspath(bddl_path)
            exists = os.path.isfile(bddl_path) or os.path.isfile(abs_path)
            print(colored(f"[BDDL debug] select_and_load_bddl: bddl_path={bddl_path!r}, abs={abs_path!r}, exists={exists}", "red"), flush=True)
            if os.path.isfile(bddl_path):
                with open(bddl_path, encoding="utf-8") as f:
                    text = f.read()
                print(colored(f"[BDDL debug] Loaded BDDL from {bddl_path!r} ({len(text)} chars)", "red"), flush=True)
                return text
            if os.path.isfile(abs_path):
                with open(abs_path, encoding="utf-8") as f:
                    text = f.read()
                print(colored(f"[BDDL debug] Loaded BDDL from abs path {abs_path!r} ({len(text)} chars)", "red"), flush=True)
                return text
            # If user configured a non-existent path, we silently ignore
            # and fall back to normal scene loading.
            print(colored(f"[BDDL debug] BDDL file not found, skipping", "red"), flush=True)

        # Directory mode.
        if bddl_dir and os.path.isdir(bddl_dir):
            candidates = [
                os.path.join(bddl_dir, f)
                for f in os.listdir(bddl_dir)
                if f.lower().endswith(".bddl")
            ]
            if not candidates:
                return None

            bddl_mode = (bddl_mode or "first").lower()
            selected_path: Optional[str]
            if bddl_mode == "random":
                selected_path = random.choice(candidates)
            else:
                # default / "first": deterministic ordering
                candidates.sort()
                selected_path = candidates[0]

            if selected_path and os.path.isfile(selected_path):
                with open(selected_path, encoding="utf-8") as f:
                    return f.read()

        # No usable BDDL.
        return None

    @staticmethod
    def parse_bddl(text: str) -> BDDLSpec:
        """Parse BDDL text into a BDDLSpec.

        For now we:
        - Keep raw text.
        - Extract fixture poses from (:fixture-poses ...) block.
        - Leave scene_meta mostly empty (can be extended later).
        """
        fixture_specs = BDDLFixtureBridge._parse_fixture_poses_block(text)
        for s in fixture_specs:
            print(colored(f"[BDDL debug] parse_bddl: fixture_poses entry name={s.name!r} pos={s.position} rot_deg={s.rotation_euler_deg}", "red"), flush=True)
        return BDDLSpec(
            scene_meta={},
            fixture_poses=fixture_specs,
            raw_text=text,
        )

    @staticmethod
    def bddl_to_fixture_poses(
        spec: BDDLSpec,
        stage,
    ) -> List[FixturePoseSpec]:
        """Convert BDDLSpec to a list of FixturePoseSpec.

        At runtime we simply trust BDDL's fixture list and do not try
        to infer / fill the remaining fixtures; those keep their
        original floorplan poses.
        """
        # In the future we can validate against the actual stage here.
        return list(spec.fixture_poses)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_fixture_poses_block(text: str) -> List[FixturePoseSpec]:
        """Extract (:fixture-poses ...) block and parse each line.

        Expected sub-lines (ignoring comments / empty lines):

            (fridge_1  0.50   1.20   0.00    0    0   90)
        """
        lines = text.splitlines()
        block_lines: List[str] = []

        in_block = False
        open_paren_count = 0

        for line in lines:
            stripped = line.strip()
            if not in_block:
                if stripped.startswith("(:fixture-poses"):
                    in_block = True
                    open_paren_count = stripped.count("(") - stripped.count(")")
                    # Keep the following lines only; the header itself doesn't
                    # contain specs.
                continue

            # We are inside the block
            open_paren_count += stripped.count("(") - stripped.count(")")
            if stripped:
                block_lines.append(stripped)

            if open_paren_count <= 0:
                # Reached end of (:fixture-poses ...) block
                break

        specs: List[FixturePoseSpec] = []
        for line in block_lines:
            # Skip comments
            if line.startswith(";"):
                continue
            if not line.startswith("("):
                continue

            # Remove outer parentheses, then split
            content = line
            if content.endswith(")"):
                content = content[:-1]
            content = content.lstrip("(").strip()
            if not content:
                continue

            parts = content.split()
            if len(parts) != 7:
                # Not in the expected (name x y z rx ry rz) format
                continue

            name = parts[0]
            try:
                x, y, z, rx, ry, rz = [float(p) for p in parts[1:]]
            except ValueError:
                continue

            specs.append(
                FixturePoseSpec(
                    name=name,
                    position=(x, y, z),
                    rotation_euler_deg=(rx, ry, rz),
                )
            )

        return specs

