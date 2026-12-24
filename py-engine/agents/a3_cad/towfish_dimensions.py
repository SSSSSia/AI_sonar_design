"""拖鱼配方的主体与前端拖曳环在 STEP 中已熔合，不能按网格分段猜半径。"""
from __future__ import annotations

import math

# 只对已知配方使用此拓扑。尺寸由实体提供，参数表只用于关联名称和 ID。
_TARGETS = {
    "主体半径": ("主体", "length", 1),
    "主体耐压段外径": ("主体", "diameter", 2),
    "主体耐压段长度": ("主体", "length", 0),
    "拖曳环外半径": ("拖曳环外壁", "length", 1),
    "拖曳环外径": ("拖曳环外壁", "diameter", 2),
    "拖曳环内半径": ("拖曳环内孔", "length", 1),
    "拖曳环内径": ("拖曳环内孔", "diameter", 2),
}


def identify_faces(rows):
    if not all(math.isfinite(c[k]) for c in rows for k in ("radius", "x0", "x1")):
        return {}
    outer = sorted((c for c in rows if not c["inner"]), key=lambda c: c["x0"])
    inner = [c for c in rows if c["inner"]]
    if len(outer) != 2 or len(inner) != 1:
        return {}
    ring, body = outer
    bore = inner[0]
    eps = 1e-5
    if not (ring["x1"] < body["x0"] and body["x1"] - body["x0"] > ring["x1"] - ring["x0"] > 0
            and 0 < bore["radius"] < ring["radius"] and body["radius"] > 0
            and abs(bore["x0"] - ring["x0"]) <= eps and bore["x0"] < bore["x1"] <= ring["x1"] + eps):
        return {}
    return {"主体": body, "拖曳环外壁": ring, "拖曳环内孔": bore}


def _end_dimensions(faces, planes, discs=()):
    """配方沿 +X 布置首锥，尾锥端在环的后方。只有成对的端面才可确定跨度。"""
    eps = 1e-4
    if not faces:
        return {}
    body, ring = faces["主体"], faces["拖曳环外壁"]
    dims = {}
    planes = [p for p in planes if len(p) == 6 and all(math.isfinite(x) for x in p)
              and all(p[i] <= p[i+1] for i in (0, 2, 4))]
    ends = [p for p in planes if p[1] - p[0] < eps and p[3] > eps and abs(p[2] + p[3]) < eps
            and abs(p[4] + p[5]) < eps and abs(p[3] - p[5]) < eps]
    fore = [p for p in ends if p[0] > body["x1"] + eps]
    aft = [p for p in ends if p[1] < ring["x0"] - eps]
    if len(fore) == len(aft) == 1:
        dims.update({"总长": fore[0][1] - aft[0][0], "首锥长度": fore[0][1] - body["x1"],
                     "尾锥长度": body["x0"] - aft[0][0]})
        for name, end in (("首端小端半径", fore[0]), ("尾端小端半径", aft[0])):
            circles = [d for d in discs if abs(d["x"] - end[0]) < eps]
            if len(circles) == 1 and abs(circles[0]["radius"] - end[3]) < eps:
                dims[name] = circles[0]["radius"]
    wings = [p for p in planes if p[3] - p[2] < eps and abs(p[2]) > body["radius"] and p[5] > eps
             and abs(p[4] + p[5]) < eps and body["x0"] < p[0] < p[1] < body["x1"]]
    if len(wings) == 2:
        left, right = wings
        if abs(left[2] + right[3]) < eps and all(abs(left[i] - right[i]) < eps for i in (0, 1, 4, 5)):
            dims.update({"翼展（单侧）": abs(left[2]), "单侧翼展": abs(left[2]),
                         "翼弦长": left[1] - left[0], "翼厚": left[5] - left[4]})
    return dims


# 同一个声明对象可同时包含可测与不可测尺寸。用角色和会话参数名做双重校验。
_ROLES = {
    "pressure_hull": {"主体半径", "主体耐压段长度", "主体耐压段外径"},
    "nose_cone": {"首锥长度", "首端小端半径"},
    "tail_cone": {"尾锥长度", "尾端小端半径"},
    "stabilizer_fin": {"翼弦长", "翼展（单侧）", "单侧翼展", "翼厚"},
    "drag_ring": {"拖曳环外半径", "拖曳环外径", "拖曳环内半径", "拖曳环内径", "拖曳环宽度", "拖曳环嵌入段长"},
}
_KNOWN = set.union(*_ROLES.values()) | {"总长"}


def _measure(pid, name, faces, extents):
    role, dim, factor = _TARGETS.get(name, ("端面实测", "length", 0))
    if name in ("拖曳环宽度", "拖曳环嵌入段长"):
        # 熔合遮蔽了内部边界，外壁可见长度不能替代任何一个原始尺寸。
        role = "拖曳环内部边界"
    face = faces.get(role)
    measured, method = None, "none"
    if name in extents:
        measured = extents[name]
        method = "radius_derived" if name.endswith("半径") else "bbox_axis"
    elif face:
        if factor:
            measured, method = face["radius"] * factor, "radius_derived"
        else:
            measured, method = face["x1"] - face["x0"], "bbox_axis"
    return role, {"param_id": pid, "dim_type": dim, "measurement": method,
                  "measured_mm": round(measured, 5) if measured is not None else None}


def _unlink(features, ids):
    for feature in features:
        if feature.get("linked_param_id") in ids:
            feature["linked_param_id"] = None
            feature["geometry"].pop("linked_dim", None)


def declared_dimensions(params, features, decls, rows, planes=(), discs=()):
    """保持配方对象及原参数 ID。融合后的网格片段不能替代对象或补全缺失测量。"""
    faces = identify_faces(rows)
    extents = _end_dimensions(faces, planes, discs)
    names = {p["id"]: p["name"] for p in params}
    objects = []
    ids = set()
    for decl in decls:
        entries = []
        role = decl["role"]
        for spec in decl["params"]:
            pid = spec["param_id"]
            ids.add(pid)
            name = names.get(pid)
            if name in _ROLES.get(role, ()):
                _, entry = _measure(pid, name, faces, extents)
            else:
                entry = {**spec, "measurement": "none", "measured_mm": None}
            entries.append(entry)
        # verified 只表示已定位对象。A4 对其中每个参数再独立判定，缺失值保留未核。
        bound = any(entry["measured_mm"] is not None for entry in entries)
        objects.append({**decl, "params": entries, "feature_id": None,
                        "status": "verified" if bound else "unmatched",
                        **({"basis": "geometry_unique"} if bound else {})})
    _unlink(features, ids)
    return {"version": "1", "identity_basis": "declared_objects", "objects": objects}


def apply_dimensions(params, features, mapping, rows, planes=(), discs=()):
    """无对象声明的历史配方，按参数逐一登记几何候选。"""
    faces = identify_faces(rows)
    extents = _end_dimensions(faces, planes, discs)
    updates = {}
    for param in params:
        name = param.get("name")
        if name not in _KNOWN:
            continue
        pid = param["id"]
        role, entry = _measure(pid, name, faces, extents)
        measured = entry["measured_mm"]
        updates[pid] = {
            "object_id": pid, "role": role, "feature_id": None,
            "status": "verified" if measured is not None else "unmatched",
            **({"basis": "geometry_candidate"} if measured is not None else {}),
            "params": [entry],
        }
    if not updates:
        return mapping
    _unlink(features, updates)
    objects = [o for o in (mapping or {}).get("objects", []) if o["object_id"] not in updates]
    return {"version": "1", "identity_basis": "geometry_candidates", "objects": objects + list(updates.values())}
