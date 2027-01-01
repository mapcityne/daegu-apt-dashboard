"""admdongkor(github.com/vuski/admdongkor, 통계청 행정동 경계) 행정동 경계 → 시군구 경계(합치고 단순화) → daegu-apt/site_geo/sgg.json"""
import json, sys
from collections import defaultdict
from shapely.geometry import shape, mapping
from shapely.ops import unary_union
src, out, tol = sys.argv[1], sys.argv[2], float(sys.argv[3])
d = json.load(open(src))
parts = defaultdict(list)
for f in d["features"]:
    parts[f["properties"]["sgg"]].append(shape(f["geometry"]).buffer(0))
res = {}
for code, gs in parts.items():
    g = unary_union(gs).simplify(tol, preserve_topology=True)
    polys = [g] if g.geom_type == "Polygon" else list(g.geoms)
    rings = []
    for p in polys:
        if p.area < (tol * 3) ** 2:  # 아주 작은 섬은 버림
            continue
        rings.append([[round(x, 4), round(y, 4)] for x, y in p.exterior.coords])
    pt = g.representative_point()
    res[code] = {"c": [round(pt.x, 4), round(pt.y, 4)], "r": rings}
json.dump(res, open(out, "w"), separators=(",", ":"))
print(len(res), "시군구")
