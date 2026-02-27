from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Iterable, List, Sequence

from pxr import Gf, Usd, UsdGeom

from lw_benchhub.utils.usd_utils import OpenUsd as usd
from termcolor import colored


@dataclass
class FixturePoseSpec:
    """Lightweight pose spec for a single fixture.

    This is the neutral bridge structure between USD / BDDL / (future) LLM.
    Rotation is stored as XYZ Euler angles in degrees to match existing USD attrs.
    """

    name: str
    position: Sequence[float]  # (x, y, z)
    rotation_euler_deg: Sequence[float]  # (rx, ry, rz) in degrees


class FixturePoseBridge:
    """Bridge utilities between USD stage and FixturePoseSpec."""

    @staticmethod
    def stage_to_fixture_poses(
        stage,
        fixture_names: Iterable[str],
    ) -> List[FixturePoseSpec]:
        """Export current fixture poses from a USD stage.

        Only fixtures whose prims can be found are returned.
        """
        root_prim = stage.GetPseudoRoot()
        specs: List[FixturePoseSpec] = []

        for name in fixture_names:
            prims = usd.get_prim_by_name(root_prim, name, only_xform=True)
            if not prims:
                # silently skip missing fixtures to keep this bridge non-intrusive
                continue
            prim = prims[0]

            translate_attr = prim.GetAttribute("xformOp:translate")
            rotate_attr = prim.GetAttribute("xformOp:rotateXYZ")

            pos = translate_attr.Get() if translate_attr.IsValid() else (0.0, 0.0, 0.0)
            rot = rotate_attr.Get() if rotate_attr.IsValid() else (0.0, 0.0, 0.0)

            specs.append(
                FixturePoseSpec(
                    name=name,
                    position=tuple(pos),
                    rotation_euler_deg=tuple(rot),
                )
            )

        return specs

    @staticmethod
    def apply_fixture_poses_to_stage(
        stage,
        specs: Iterable[FixturePoseSpec],
    ) -> None:
        """Apply a set of fixture poses to the USD stage in-place.

        - Only affects fixtures whose prims can be found.
        - Non-existent fixtures are skipped silently.
        - Uses/creates xformOp:translate and xformOp:rotateXYZ ops.
        """
        root_prim = stage.GetPseudoRoot()

        for spec in specs:
            print(colored(f"[BDDL debug] apply_fixture_poses: spec name={spec.name!r} pos={spec.position} rot_deg={spec.rotation_euler_deg}", "red"), flush=True)
            prims = usd.get_prim_by_name(root_prim, spec.name, only_xform=True)
            if not prims:
                print(colored(f"[BDDL debug] apply_fixture_poses: prim NOT found for name={spec.name!r} (get_prim_by_name returned empty, only_xform=True)", "red"), flush=True)
                continue

            prim = prims[0]
            print(colored(f"[BDDL debug] apply_fixture_poses: prim found path={prim.GetPath()} type={prim.GetTypeName()}", "red"), flush=True)
            xformable = UsdGeom.Xformable(prim)
            if not xformable:
                print(colored(f"[BDDL debug] apply_fixture_poses: prim is not Xformable, skip", "red"), flush=True)
                continue

            # Try to reuse existing ops if present
            translate_op = None
            rotate_op = None

            for op in xformable.GetOrderedXformOps():
                op_type = op.GetOpType()
                if op_type == UsdGeom.XformOp.TypeTranslate:
                    translate_op = op
                elif op_type == UsdGeom.XformOp.TypeRotateXYZ:
                    rotate_op = op

            if translate_op is None:
                translate_op = xformable.AddTranslateOp()
            if rotate_op is None:
                rotate_op = xformable.AddRotateXYZOp()

            tx, ty, tz = spec.position
            rx, ry, rz = spec.rotation_euler_deg

            translate_op.Set(Gf.Vec3f(float(tx), float(ty), float(tz)))
            rotate_op.Set(Gf.Vec3f(float(rx), float(ry), float(rz)))
            print(colored(f"[BDDL debug] apply_fixture_poses: set translate=({tx},{ty},{tz}) rotate=({rx},{ry},{rz}) for {spec.name!r} -> OK", "red"), flush=True)

    @staticmethod
    def create_bddl_overlay_and_composition(
        stage,
        specs: List[FixturePoseSpec],
        original_usd_path: str,
    ) -> str:
        """Create a single USD file: reference original + local overrides for BDDL poses.

        Does not copy the original USD. The output file has:
        1. Root prim references the original USD (full scene).
        2. Same root layer contains override prims for each BDDL fixture with new xform.
        When the simulator loads this file, it gets original + overrides. No sublayers.
        Returns the absolute path to the output file to use as scene_usd_path.
        """
        root_prim = stage.GetPseudoRoot()
        original_abs = os.path.abspath(original_usd_path)
        dir_name = os.path.dirname(original_abs)
        base = os.path.splitext(os.path.basename(original_abs))[0]
        composition_path = os.path.join(dir_name, f"{base}_bddl.usd")
        # Use relative path for reference so the file is portable under same dir
        original_rel = os.path.basename(original_abs)

        # New stage for the composition file (will be the one we pass to Background)
        comp_stage = Usd.Stage.CreateNew(composition_path)
        # Get the default prim path from the original stage (e.g. /world)
        default_prim = stage.GetDefaultPrim()
        ref_prim_path = default_prim.GetPath() if default_prim else stage.GetPseudoRoot().GetPath()
        if not ref_prim_path or ref_prim_path == "/":
            ref_prim_path = "/world"
        # Create root prim that references the original USD
        ref_prim = comp_stage.OverridePrim(ref_prim_path)
        ref_prim.GetReferences().AddReference(original_rel)
        # Add local overrides for each BDDL fixture (same layer as the reference, so overrides win)
        for spec in specs:
            prims = usd.get_prim_by_name(root_prim, spec.name, only_xform=True)
            if not prims:
                continue
            prim_path = prims[0].GetPath()
            over = comp_stage.OverridePrim(prim_path)
            # Use XformCommonAPI to avoid duplicating existing xformOps (translate / rotateXYZ).
            xform_api = UsdGeom.XformCommonAPI(over)
            # Translate: XformCommonAPI 期望的是 GfVec3d
            xform_api.SetTranslate(Gf.Vec3d(*spec.position))
            # Rotate: XformCommonAPI 期望的是 GfVec3f
            xform_api.SetRotate(
                Gf.Vec3f(*spec.rotation_euler_deg),
                UsdGeom.XformCommonAPI.RotationOrderXYZ,
            )
        comp_stage.SetDefaultPrim(comp_stage.GetPrimAtPath(ref_prim_path))
        comp_stage.GetRootLayer().Save()

        return os.path.abspath(composition_path)

