# Vendored from github.com/Mafumaful/poseMarker @87d3103 src/posemarker/io.py; see VENDORED.md.
"""模型资产加载。格式定义见 docs/INTERFACE.md。

一个资产目录 ``data/models/<name>/``::

    mesh.obj  grasps.npz  meta.json  [collision.obj]

约定：米；物体系 O；``T_O_G`` 把抓取系 G 的点变到 O（``p_O = T_O_G @ p_G``）；
G 系 +y 为闭合轴、+z 为接近方向、+x = y × z，原点在两指腹接触中点附近。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

__all__ = ["DEFAULT_DATA_DIR", "GRASP_FIELDS", "GraspAsset", "Mesh", "list_assets", "load_asset", "load_obj"]

SCHEMA = "posemarker.grasp_asset/1"
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "models"

#: grasps.npz 必需字段 -> (除第 0 维外的形状, dtype 种类)。dtype 种类用 numpy 的 kind 字符。
GRASP_FIELDS: dict[str, tuple[tuple[int, ...], str]] = {
    "grasp_id": ((), "i"),
    "T_O_G": ((4, 4), "f"),
    "contact_points_O": ((2, 3), "f"),
    "contact_normals_O": ((2, 3), "f"),
    "approach_O": ((3,), "f"),
    "contact_width_m": ((), "f"),
    "pregrasp_opening_m": ((), "f"),
    "pad_offset_m": ((), "f"),
    "approach_angle_from_down_deg": ((), "f"),
    "antipodal_margin": ((), "f"),
    "pad_edge_margin_m": ((), "f"),
    "score": ((), "f"),
    "closure_ok": ((), "b"),
    "stage": ((), "U"),
    "reject_reason": ((), "U"),
}


@dataclass
class Mesh:
    vertices: np.ndarray  # (V, 3) float64
    faces: np.ndarray  # (F, 3) int64，三角面

    @property
    def aabb(self) -> tuple[np.ndarray, np.ndarray]:
        return self.vertices.min(0), self.vertices.max(0)

    @property
    def diagonal(self) -> float:
        lo, hi = self.aabb
        return float(np.linalg.norm(hi - lo))


def load_obj(path: str | Path) -> Mesh:
    """最小 OBJ 读取：只要 ``v`` 与 ``f``，多边形面按扇形三角化，支持 ``v/vt/vn`` 与负索引。"""
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    for ln in Path(path).read_text().splitlines():
        if ln.startswith("v "):
            verts.append([float(x) for x in ln.split()[1:4]])
        elif ln.startswith("f "):
            idx = []
            for tok in ln.split()[1:]:
                i = int(tok.split("/")[0])
                idx.append(i - 1 if i > 0 else len(verts) + i)
            for k in range(1, len(idx) - 1):
                faces.append([idx[0], idx[k], idx[k + 1]])
    if not verts or not faces:
        raise ValueError(f"{path}: 没有读到顶点或面")
    v = np.asarray(verts, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int64)
    if f.min() < 0 or f.max() >= len(v):
        raise ValueError(f"{path}: 面索引越界")
    return Mesh(v, f)


@dataclass
class GraspAsset:
    name: str
    root: Path
    mesh: Mesh
    collision: Mesh | None
    grasps: dict[str, np.ndarray]
    meta: dict

    def __len__(self) -> int:
        return len(self.grasps["grasp_id"])

    def select(
        self,
        *,
        closure_ok: bool | None = None,
        top_k: int | None = None,
        seed: int | None = None,
        diverse: bool = False,
        min_dist_m: float = 0.02,
        min_angle_deg: float = 30.0,
    ) -> np.ndarray:
        """返回候选下标。

        ``closure_ok`` 过滤闭合筛选状态；``top_k`` 取分数最高的 k 个（score 越大越好）；
        给了 ``seed`` 则改为随机抽 k 个。``diverse=True`` 时先按分数降序做 NMS：
        只有当新候选与每个已选候选「接触中点相距 ≥ min_dist_m」或「接近方向夹角 ≥ min_angle_deg」
        或「闭合轴夹角 ≥ min_angle_deg（不计正负号）」之一成立时才保留——
        否则 Top-K 往往是同一个抓取的上百个近似重复。
        """
        idx = np.arange(len(self))
        if closure_ok is not None:
            idx = idx[self.grasps["closure_ok"] == closure_ok]
        if seed is not None and top_k is not None and len(idx) > top_k:
            return np.sort(np.random.default_rng(seed).choice(idx, size=top_k, replace=False))
        idx = idx[np.argsort(-self.grasps["score"][idx], kind="stable")]
        if diverse and len(idx):
            idx = self._nms(idx, top_k, min_dist_m, min_angle_deg)
        elif top_k is not None:
            idx = idx[:top_k]
        return idx

    def _nms(self, order: np.ndarray, top_k: int | None, min_dist: float, min_angle_deg: float) -> np.ndarray:
        T = self.grasps["T_O_G"][order]
        pos = T[:, :3, 3]
        z = T[:, :3, 2]  # 接近方向
        y = T[:, :3, 1]  # 闭合轴
        cos_min = np.cos(np.deg2rad(min_angle_deg))
        keep: list[int] = []
        for i in range(len(order)):
            if keep:
                k = np.asarray(keep)
                far = np.linalg.norm(pos[k] - pos[i], axis=1) >= min_dist
                app = z[k] @ z[i] <= cos_min
                clo = np.abs(y[k] @ y[i]) <= cos_min
                if not np.all(far | app | clo):
                    continue
            keep.append(i)
            if top_k is not None and len(keep) >= top_k:
                break
        return order[np.asarray(keep, dtype=np.int64)]


def _check_pose(T: np.ndarray, name: str, atol: float = 1e-5) -> None:
    R = T[:, :3, :3]
    if np.abs(R @ R.transpose(0, 2, 1) - np.eye(3)).max() > atol:
        raise ValueError(f"{name}: 旋转部分不正交")
    if np.abs(np.linalg.det(R) - 1.0).max() > atol:
        raise ValueError(f"{name}: 行列式不是 +1（含镜像）")
    if np.abs(T[:, 3, :] - np.array([0, 0, 0, 1.0])).max() > atol:
        raise ValueError(f"{name}: 最后一行不是 [0,0,0,1]")


def _validate_grasps(g: dict[str, np.ndarray], where: str) -> None:
    n = len(g["grasp_id"]) if "grasp_id" in g else 0
    for key, (tail, kind) in GRASP_FIELDS.items():
        if key not in g:
            raise ValueError(f"{where}: grasps.npz 缺字段 {key!r}")
        a = g[key]
        if a.shape != (n, *tail):
            raise ValueError(f"{where}: 字段 {key!r} 形状 {a.shape}，期望 {(n, *tail)}")
        if a.dtype.kind != kind and not (kind == "f" and a.dtype.kind == "f"):
            raise ValueError(f"{where}: 字段 {key!r} dtype={a.dtype}，期望种类 {kind!r}")
    _check_pose(g["T_O_G"], f"{where}:T_O_G")


def load_asset(name_or_dir: str | Path, data_dir: str | Path = DEFAULT_DATA_DIR) -> GraspAsset:
    p = Path(name_or_dir)
    root = p if p.is_dir() else Path(data_dir) / str(name_or_dir)
    if not root.is_dir():
        raise FileNotFoundError(f"找不到资产目录 {root}；可用：{', '.join(list_assets(data_dir)) or '(空)'}")
    meta = json.loads((root / "meta.json").read_text())
    if meta.get("schema") != SCHEMA:
        raise ValueError(f"{root}: schema={meta.get('schema')!r}，期望 {SCHEMA!r}")
    with np.load(root / "grasps.npz", allow_pickle=False) as z:
        grasps = {k: z[k] for k in z.files}
    _validate_grasps(grasps, str(root))
    col = root / "collision.obj"
    return GraspAsset(
        name=root.name,
        root=root,
        mesh=load_obj(root / "mesh.obj"),
        collision=load_obj(col) if col.is_file() else None,
        grasps=grasps,
        meta=meta,
    )


def list_assets(data_dir: str | Path = DEFAULT_DATA_DIR) -> list[str]:
    d = Path(data_dir)
    return sorted(p.name for p in d.iterdir() if (p / "grasps.npz").is_file()) if d.is_dir() else []
