"""장면 USD에서 OpenFOAM 사례 정의(메시 만들기 + 경계 + 랙 원천항)를 만든다. 시각화 목적의 비교용이다.

hall60_sim.py의 read_hall / Layout / crac_returns를 읽기만 해서 쓴다(수정하지 않음). 그래서 우리 솔버와 같은 칸 나눔, 같은 유량을 쓴다.

실행 (sim/thermal 폴더에서. usd-core, numpy, Warp가 있는 환경이면 어디서든. 2026-11-15 experiments/openfoam_baseline에서 옮김, docs/30 M12):
    uv run --python 3.13 python ../openfoam/gen_case.py --scenario normal --out ../../experiments/openfoam_baseline/cases/normal_dx10
옵션: --scenario normal|crac02_06_off, --dx 0.1(m), --no-buoyancy, --scheme upwind|linearUpwind, --power 10(kW), --iters 3000
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CAC_ROOF_OPEN = 0.02  # 냉기 통로 격리 지붕의 틈 비율(가상 값, docs/34)
# 천장 회수 HAC의 냉기 통로 위 천장 판(Ceiling_Cold_*)을 틈 판(다공질 저항)으로 둘 때의 틈 비율(가상 값, CAC 지붕과 같다).
# 기본은 예전 방식(막힌 판, 급기가 모자라면 통째로 엶)이고, 샘플 명세에 "ceil_porous": true가 있을 때만 쓴다.
# 시험 결과(V2 3.3): 급기가 모자라지 않은 사례도 1~3도 바뀌므로 학습 사례 전체를 다시 계산하기 전에는 기본으로 바꾸지 않는다
CEIL_COLD_OPEN = 0.02
sys.path.insert(0, str(REPO / "sim" / "thermal"))
from dct_thermal import hall60_sim as h  # noqa: E402

HDR = """FoamFile
{{
    version     2.0;
    format      ascii;
    class       {cls};
    {loc}object      {obj};
}}
"""


def head(cls, obj, loc=None):
    return HDR.format(cls=cls, obj=obj, loc=f'location    "{loc}";\n    ' if loc else "")


def vec(v):
    return "(" + " ".join(f"{x:.6g}" for x in v) + ")"


class Box:
    """칸 인덱스 범위를 미터 좌표 상자로 바꾼다. 칸 중심만 들어오도록 0.01 m 줄인다."""

    def __init__(self, xs, xe, ys, ye, zs, ze, dx):
        self.lo = np.array([xs, ys, zs]) * dx + 0.01
        self.hi = np.array([xe, ye, ze]) * dx - 0.01


def voxel(item, dx, shape):
    (x0, y0, z0), (x1, y1, z1) = item["min"], item["max"]
    nx, ny, nz = shape
    xs, xe = h.rng(x0, x1, nx); ys, ye = h.rng(y0, y1, ny); zs, ze = h.rng(z0, z1, nz)
    return xs, xe, ys, ye, zs, ze



def rack_heat_box(rg, front, dx, shape, gap_m):
    """랙 열을 넣는 칸 범위(V4): 랙 영역에서 앞면 쪽 gap_m(칸 단위로 반올림)을 뺀 나머지. gap_m이 0이면 랙 영역 전체.
    다공질 랙 앞쪽 칸에 열을 넣으면 난류 확산이 들어오는 바람을 거슬러 랙 앞 칸을 데워 입구 온도가 약 0.3도 높게 나온다."""
    b = list(voxel(rg, dx, shape))
    ng = int(round(gap_m / dx))
    if ng > 0:
        axis, sign = front
        lo, hi = b[2 * axis], b[2 * axis + 1]
        if sign > 0:  # 앞면이 높은 쪽 끝
            b[2 * axis + 1] = hi - ng
        else:
            b[2 * axis] = lo + ng
        assert b[2 * axis + 1] - b[2 * axis] > 0, "열 칸이 남지 않는다"
    return tuple(b)


def rack_front_box(rg, front, dx, shape, gap_m):
    """랙 영역에서 열을 넣지 않는 앞면 쪽 칸 범위(rack_heat_box의 나머지). gap_m이 0이면 None."""
    full = list(voxel(rg, dx, shape)); hb = rack_heat_box(rg, front, dx, shape, gap_m)
    if tuple(full) == hb:
        return None
    axis = front[0]
    if hb[2 * axis] == full[2 * axis]:  # 열 칸이 낮은 쪽 끝부터: 앞 칸은 그 위
        full[2 * axis] = hb[2 * axis + 1]
    else:
        full[2 * axis + 1] = hb[2 * axis]
    return tuple(full)


def rack_plate_boxes(hall_g, solids, dx, shape):
    """랙 판 칸 범위 목록(V4): 랙마다 맨 위 한 층, 그리고 옆 방향(앞뒤가 아닌 수평 축) 양쪽 중 바깥 칸이 다른 랙이나 고체가 아닌 쪽의 한 줄."""
    blocked = np.zeros(shape, dtype=bool)
    for it in list(hall_g["racks"]) + list(solids):
        xs, xe, ys, ye, zs, ze = voxel(it, dx, shape)
        blocked[xs:xe, ys:ye, zs:ze] = True
    out = []
    for r in hall_g["racks"]:
        xs, xe, ys, ye, zs, ze = voxel(r, dx, shape)
        out.append((xs, xe, ys, ye, ze - 1, ze))
        side = 1 - r["front"][0]  # 앞뒤 축이 y(1)면 옆은 x(0), x(0)면 y(1)
        lo, hi = ((xs, xe), (ys, ye))[side]
        for col, nb in ((lo, lo - 1), (hi - 1, hi)):
            if nb < 0 or nb >= shape[side]:
                continue
            nbsl = [slice(xs, xe), slice(ys, ye), slice(zs, ze)]
            nbsl[side] = slice(nb, nb + 1)
            if blocked[tuple(nbsl)].all():
                continue
            b = [xs, xe, ys, ye, zs, ze - 1]
            b[2 * side], b[2 * side + 1] = col, col + 1
            out.append(tuple(b))
    return out

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="", help="normal 또는 crac02_06_off(기존 사례 이름). --fail을 쓰면 생략 가능")
    ap.add_argument("--fail", default=None, help="정지시킬 CRAC 이름(쉼표로 여러 대, 예: CRAC_03,CRAC_07). 빈 문자열이면 고장 없음")
    ap.add_argument("--scene", type=Path, default=None, help="장면 USD 경로(기본 usd/scenes/hall01.usda). 랙 배치를 바꾼 복사본도 가능")
    ap.add_argument("--dx", type=float, default=0.10)
    ap.add_argument("--no-buoyancy", action="store_true")
    ap.add_argument("--scheme", choices=["upwind", "linearUpwind"], default="upwind")
    ap.add_argument("--power", type=float, default=10.0, help="랙 1기 전력(kW). hall60_sim.py 기본값과 같다")
    ap.add_argument("--iters", type=int, default=3000)
    ap.add_argument("--conservative", action="store_true", help="수렴이 어려운 사례용: 이완 낮춤(U 0.5, p_rgh 0.2), 압력 잔차 기준 1e-3")
    ap.add_argument("--dflow", type=float, default=2e7, help="랙 흐름 방향 Darcy 저항 d(1/m^2)")
    ap.add_argument("--spec", type=Path, default=None, help="샘플 명세 JSON(surrogate/samples.json 또는 한 샘플). fan, row_power_kw, remove를 쓴다. --fail, --power, --scene보다 우선")
    ap.add_argument("--sample", default=None, help="--spec이 샘플 목록일 때 고를 id")
    ap.add_argument("--rack-plates", action="store_true", help="랙 윗판과 줄 끝 옆판(랙 영역 안 바깥 한 칸을 고체로). 명세의 rack_plates와 같다(V4, experiments/results/V4_rack_enclosure.md)")
    ap.add_argument("--ceil-porous", action="store_true", help="냉기 통로 천장을 늘 틈 판으로. 명세의 ceil_porous와 같다(V2 3.3)")
    ap.add_argument("--rack-heat-gap", type=float, default=None, help="랙 앞면 쪽 이 깊이(m)에는 열을 넣지 않는다. 명세의 rack_heat_gap_m과 같다(V4, 기본 0)")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    h.DX = a.dx  # rng()와 Layout이 이 값을 읽는다
    scene = a.scene or (h.ROOT / "usd" / "scenes" / "hall01.usda")
    spec, tmp_scene = None, None
    if a.spec is not None:
        import json as _json
        import tempfile
        spec = _json.loads(a.spec.read_text(encoding="utf-8"))
        if isinstance(spec, dict) and "samples" in spec:
            spec = spec["samples"]
        if isinstance(spec, list):
            spec = next(x for x in spec if x["id"] == a.sample)
        if spec.get("remove"):
            sys.path.insert(0, str(REPO / "experiments" / "omniverse_probe"))  # 랙 제거(학습 샘플)만 실험 도구를 쓴다. 정확한 시뮬레이션 작업은 랙을 빼지 않는다
            import layout_whatif as lw  # 랙 제거는 layout_whatif.apply_edits와 같은 방식(장면 복사본, 원본은 수정하지 않음)
            tmp_scene = Path(tempfile.gettempdir()) / f"dct_gen_{spec['id']}.usda"
            lw.apply_edits(scene, tmp_scene, {"remove": list(spec["remove"])})
            scene = tmp_scene
    # 급기 온도(명세의 t_supply, 기본 hall60_sim.T_SUPPLY). 처음 공기 온도도 같은 만큼 옮긴다. TRef(부력 기준)는 그대로 둔다(docs/32 V2)
    t_sup = float(spec.get("t_supply", h.T_SUPPLY)) if spec else h.T_SUPPLY
    t_init = h.T_INIT + (t_sup - h.T_SUPPLY)
    hall = h.read_hall(scene)
    lay = h.Layout(hall)
    nx, ny, nz = lay.shape
    plenum = hall.get("plenum")
    z_off = lay.z_off_cm
    hall_g = h.shift_hall_z(hall, z_off) if plenum else hall  # 칸 위치를 정할 때 쓰는 홀(이중 바닥이면 z를 올린 것)
    dx = a.dx
    names = [c["name"] for c in hall["cracs"]]
    fan = np.ones(len(names), dtype=np.float32)
    fail = a.fail if a.fail is not None else ("CRAC_02,CRAC_06" if a.scenario == "crac02_06_off" else "")
    for n in [x.strip() for x in fail.split(",") if x.strip()]:
        fan[names.index(n)] = 0.0
    if spec is not None:
        fail = "spec"
        for n, v in spec["fan"].items():
            fan[names.index(n)] = float(v)
    # 랙별 전력(kW). 샘플 명세는 줄별 전력(랙 이름 번호로 줄을 정함: Rack_01~10 = 1번 줄)
    rack_kw = [a.power] * len(hall["racks"])
    if spec is not None:
        rack_kw = [float(spec["row_power_kw"][(int(r["name"].split("_")[1]) - 1) // 10]) for r in hall["racks"]]
        for i, r in enumerate(hall["racks"]):  # 랙별 전력이 있으면 줄 전력보다 우선(시뮬레이션 작업, docs/31)
            if r["name"] in spec.get("rack_power_kw", {}):
                rack_kw[i] = float(spec["rack_power_kw"][r["name"]])
    q, leak = h.crac_returns(lay, fan)
    supply = float(q.sum())
    out = a.out
    for d in ("0.orig", "constant", "system"):
        (out / d).mkdir(parents=True, exist_ok=True)

    # ---- 메시: 한 덩어리 격자 -> 고체 칸 제거 ----
    (out / "system/blockMeshDict").write_text(head("dictionary", "blockMeshDict") + f"""
vertices ( (0 0 0) ({nx*dx} 0 0) ({nx*dx} {ny*dx} 0) (0 {ny*dx} 0) (0 0 {nz*dx}) ({nx*dx} 0 {nz*dx}) ({nx*dx} {ny*dx} {nz*dx}) (0 {ny*dx} {nz*dx}) );
blocks ( hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1) );
edges ();
boundary
(
    floor {{ type wall; faces ((0 3 2 1)); }}
    ceiling {{ type wall; faces ((4 5 6 7)); }}
    fixedWalls {{ type wall; faces ((0 4 7 3) (1 2 6 5) (0 1 5 4) (3 7 6 2)); }}
);
mergePatchPairs ();
""", encoding="utf-8")

    open_roofs = [aisle for aisle in range(lay.n_aisles) if leak[aisle] > 1e-9]
    roofs = sorted([p for p in hall["panels"] if p["name"].endswith("_Roof")], key=lambda p: p["min"][1])
    open_names = {roofs[i]["name"] for i in open_roofs if i < len(roofs)}  # 새는 통로의 지붕은 열어 둔다(우리 모델의 '지붕 틈' 대응)
    ceil_porous = a.ceil_porous or (bool(spec.get("ceil_porous", False)) if spec else False)
    ceil_cold = [p for p in hall_g["panels"] if ceil_porous and getattr(lay, "ceiling", False) and p["name"].startswith("Ceiling_Cold_")]
    if ceil_cold:
        # 틈 판 방식(선택): 냉기 통로 위 천장 판은 늘 틈이 있는 판(CEIL_COLD_OPEN). 공조기가 모자라면 넘치는 공기가 이 틈으로 샌다
        open_names = set()
    elif getattr(lay, "ceiling", False) and leak.sum() > 1e-9:
        # 천장 회수 방식(docs/35): 공조기가 모자라면 냉기 통로 위 천장 판을 열어 회수 공간이 방으로 넘치게 한다(우리 모델의 새는 길 대응)
        open_names = {p["name"] for p in hall["panels"] if p["name"].startswith("Ceiling_Cold_")}
    # 냉기 통로 격리(CAC, docs/34): 냉기 통로 지붕은 틈이 있는 판(다공질 저항), 끝 문은 막힘
    cac = any(p["name"].startswith("ColdAisle_") for p in hall["panels"])
    cac_roofs = [p for p in hall_g["panels"] if cac and p["name"].startswith("ColdAisle_") and p["name"].endswith("_Roof")]
    solids = [c for c in hall_g["cracs"]] + [p for p in hall_g["panels"] if p["name"] not in open_names and p not in cac_roofs and p not in ceil_cold] + list(hall_g.get("obstacles", []))  # 분전반(docs/35)
    # 바닥 아래 장애물(docs/33 6장): 케이블 트레이와 배관은 막힌 칸, 케이블 구멍은 바닥판에서 저항 없이 열린 칸
    under = hall_g.get("underfloor", []) if plenum else []
    solids += [u for u in under if u["kind"] != "cutout"]
    cutouts = [u for u in under if u["kind"] == "cutout"]

    def cell_action(name, kind, action, bx):
        return f"""    {{ name {name}; type {kind}; action {action}; source boxToCell; sourceInfo {{ box {vec(bx.lo)} {vec(bx.hi)}; }} }}\n"""

    s = head("dictionary", "topoSetDict") + "\nactions\n(\n"
    for i, it in enumerate(solids):
        s += cell_action("solid", "cellSet", "new" if i == 0 else "add", Box(*voxel(it, dx, lay.shape), dx))
    if plenum:
        # 이중 바닥: 바닥판 층(바닥 아래 공간 위)을 막고 천공 타일 자리만 다시 연다(docs/33)
        kd0, kf1 = lay.floor_k
        s += cell_action("solid", "cellSet", "add", Box(0, nx, 0, ny, kd0, kf1, dx))
        for v in hall_g["vents"] + cutouts:
            xs, xe, ys, ye, _, _ = voxel(v, dx, lay.shape)
            s += cell_action("solid", "cellSet", "delete", Box(xs, xe, ys, ye, kd0, kf1, dx))
    # 랙 판(선택, V4): 다공질 랙 경계로 난류 확산이 퍼져 랙 열이 윗면과 줄 끝 옆면으로 방에 새는 것을 막는다.
    # 실제 랙의 윗판과 옆판처럼 랙 영역 안 맨 위 한 칸과, 다른 랙이나 고체에 닿지 않은 옆면 한 칸을 고체로 둔다(랙 바깥 모양은 그대로).
    # 고체가 된 칸은 랙 영역에서 빠지고, 랙 열과 바람은 남은 칸으로 나눈다(V3의 고체 겹침 처리와 같음).
    rack_plates = a.rack_plates or (bool(spec.get("rack_plates", False)) if spec else False)
    plates = rack_plate_boxes(hall_g, solids, dx, lay.shape) if rack_plates else []
    heat_gap = a.rack_heat_gap if a.rack_heat_gap is not None else (float(spec.get("rack_heat_gap_m", 0.0)) if spec else 0.0)
    for bx in plates:
        s += cell_action("solid", "cellSet", "add", Box(*bx, dx))
    s += "    { name fluid; type cellSet; action new; source cellToCell; sourceInfo { set solid; } }\n"
    s += "    { name fluid; type cellSet; action invert; }\n);\n"
    (out / "system/topoSetDict.solid").write_text(s, encoding="utf-8")
    # 고체 칸(subsetMesh로 빠지는 칸). case_voxels.npz와 랙 원천항(고체와 겹친 칸은 랙 영역에서 빠진다)에 쓴다
    solid_only = np.zeros(lay.shape, dtype=bool)
    for it in solids:
        xs, xe, ys, ye, zs, ze = voxel(it, dx, lay.shape)
        solid_only[xs:xe, ys:ye, zs:ze] = True
    if plenum:
        kd0, kf1 = lay.floor_k
        solid_only[:, :, kd0:kf1] = True
        for v in hall_g["vents"] + cutouts:
            xs, xe, ys, ye, _, _ = voxel(v, dx, lay.shape)
            solid_only[xs:xe, ys:ye, kd0:kf1] = False
    for xs, xe, ys, ye, zs, ze in plates:  # 랙 판은 타일 구멍을 다시 연 뒤에 둔다(topoSetDict.solid의 순서와 같게)
        solid_only[xs:xe, ys:ye, zs:ze] = True

    # 랙 영역(cellZone), 급기구 면, CRAC 회수 면
    s = head("dictionary", "topoSetDict") + "\nactions\n(\n"
    for i, r in enumerate(hall_g["racks"]):
        # OpenFOAM에서 한 칸은 cellZone 하나에만 속한다. 앞면 쪽 열 없는 칸(--rack-heat-gap)은 겹치지 않는 영역 rack_NN_front로 나누고
        # rack_NN은 열을 넣는 나머지 칸이다. 저항과 바람은 두 영역에 같게 준다(겹치게 만들면 rack_NN_heat가 비어 열이 0이 된다, 2026-12-09)
        fb = rack_front_box(r, hall["racks"][i]["front"], dx, lay.shape, heat_gap) if heat_gap > 0 else None
        s += cell_action(f"rack_{i+1:02d}", "cellZoneSet", "new", Box(*(rack_heat_box(r, hall["racks"][i]["front"], dx, lay.shape, heat_gap) if fb else voxel(r, dx, lay.shape)), dx))
        if fb:
            s += cell_action(f"rack_{i+1:02d}_front", "cellZoneSet", "new", Box(*fb, dx))
    if plenum:
        # 천공 타일 칸(다공질 저항을 준다)
        kd0, kf1 = lay.floor_k
        for vi, v in enumerate(hall_g["vents"]):
            xs, xe, ys, ye, _, _ = voxel(v, dx, lay.shape)
            s += cell_action("tiles", "cellZoneSet", "new" if vi == 0 else "add", Box(xs, xe, ys, ye, kd0, kf1, dx))
        if plenum.get("pedestal_pitch_cm"):
            s += cell_action("pedestals", "cellZoneSet", "new", Box(0, nx, 0, ny, 0, kd0, dx))
    for i, rf in enumerate(cac_roofs):
        s += cell_action("cac_roof", "cellZoneSet", "new" if i == 0 else "add", Box(*voxel(rf, dx, lay.shape), dx))
    for i, rf in enumerate(ceil_cold):
        s += cell_action("ceil_cold", "cellZoneSet", "new" if i == 0 else "add", Box(*voxel(rf, dx, lay.shape), dx))
    n_cold = lay.n_cold
    first = [True] * n_cold
    for vi, v in enumerate([] if plenum else hall["vents"]):
        c = lay.vent_cold[vi]
        xs, xe, ys, ye, _, _ = voxel(v, dx, lay.shape)
        lo = (xs * dx + 0.01, ys * dx + 0.01, -0.01); hi = (xe * dx - 0.01, ye * dx - 0.01, 0.01)
        s += f"    {{ name vents_c{c}_f; type faceSet; action {'new' if first[c] else 'add'}; source boxToFace; sourceInfo {{ box {vec(lo)} {vec(hi)}; }} }}\n"
        first[c] = False
    # 급기 유량은 냉기 통로별로, 그 통로를 향한 랙 유량 비율로 나눈다(hall60_sim.source_field와 같은 규칙)
    demand = np.zeros(n_cold)
    for r_idx, c in enumerate(lay.rack_cold):
        demand[c] += lay.rack_flux[r_idx]
    vent_q = [supply * demand[c] / demand.sum() if demand.sum() > 0 else 0.0 for c in range(n_cold)]
    if plenum:
        vent_q = []  # 급기구가 아니라 공조기 아래(바닥 아래 공간)로 들어온다
    # decomposePar가 병렬 계산용 경계값을 유효숫자 7자리(writePrecision)로 다시 쓰므로, 풍량은 소수 4자리로 맞추고
    # 마지막 급기구가 나머지를 받게 해서 급기 합과 회수 합이 정확히 같게 한다(안 맞으면 첫 반복에서 연속 오류로 멈춘다).
    if demand.sum() > 0 and not plenum:
        vent_q = [round(x, 4) for x in vent_q]
        vent_q[-1] = round(sum(round(float(x), 4) for x in q) - sum(vent_q[:-1]), 4)
    crac_ret = []
    crac_sup = []  # 이중 바닥: 공조기 아래 바닥판 밑면(바닥 아래 공간 맨 위)으로 찬 공기가 들어오는 면
    for i, c in enumerate(hall_g["cracs"]):
        if q[i] <= 0:
            continue
        xs, xe, ys, ye, zs, ze = voxel(c, dx, lay.shape)
        axis, sign = c["front"]
        if plenum:
            zb = lay.floor_k[0] * dx
            nm_s = f"crac_sup_{i+1:02d}"
            s += f"    {{ name {nm_s}_f; type faceSet; action new; source boxToFace; sourceInfo {{ box {vec((xs * dx + 0.01, ys * dx + 0.01, zb - 0.01))} {vec((xe * dx - 0.01, ye * dx - 0.01, zb + 0.01))}; }} }}\n"
            crac_sup.append((nm_s, float(q[i])))
        r0, r1 = c.get("return_z_cm", h.RETURN_Z_CM)  # 회수 후드가 있으면 그 앞면 높이(docs/35)
        zr0, zr1 = h.rng(r0 + z_off, r1 + z_off, nz)
        plane = (xe if sign > 0 else xs) * dx if axis == 0 else (ye if sign > 0 else ys) * dx
        if c.get("return_face") == "top":  # 윗면 회수(docs/35): 우리 계산의 회수 칸 맨 아래 층의 밑면(공조기 또는 연장 덕트 윗면)
            k0 = int(np.argwhere(lay.ret_id == i)[:, 2].min())
            lo = (xs * dx + 0.01, ys * dx + 0.01, k0 * dx - 0.01); hi = (xe * dx - 0.01, ye * dx - 0.01, k0 * dx + 0.01)
        elif axis == 0:
            lo = (plane - 0.01, ys * dx + 0.01, zr0 * dx + 0.01); hi = (plane + 0.01, ye * dx - 0.01, zr1 * dx - 0.01)
        else:
            lo = (xs * dx + 0.01, plane - 0.01, zr0 * dx + 0.01); hi = (xe * dx - 0.01, plane + 0.01, zr1 * dx - 0.01)
        nm = f"crac_ret_{i+1:02d}"
        s += f"    {{ name {nm}_f; type faceSet; action new; source boxToFace; sourceInfo {{ box {vec(lo)} {vec(hi)}; }} }}\n"
        crac_ret.append((nm, float(q[i])))
    s += ");\n"
    (out / "system/topoSetDict.zones").write_text(s, encoding="utf-8")

    s = head("dictionary", "createPatchDict") + "\npointSync false;\npatches\n(\n"
    for c in range(0 if plenum else lay.n_cold):  # 이중 바닥이면 급기구 면이 없다(공기는 바닥 아래로 들어온다)
        s += f"    {{ name vents_c{c}; patchInfo {{ type patch; }} constructFrom set; set vents_c{c}_f; }}\n"
    for nm, _ in crac_ret + crac_sup:
        s += f"    {{ name {nm}; patchInfo {{ type patch; }} constructFrom set; set {nm}_f; }}\n"
    s += ");\n"
    (out / "system/createPatchDict").write_text(s, encoding="utf-8")
    if plenum:
        # 바닥 아래 공급 합 = 회수 합이 정확히 같게(소수 4자리, 마지막이 나머지를 받음. 위 급기구와 같은 이유)
        sup = [round(x, 4) for _, x in crac_sup]
        sup[-1] = round(sum(round(qq, 4) for _, qq in crac_ret) - sum(sup[:-1]), 4)
        crac_sup = [(n, v) for (n, _), v in zip(crac_sup, sup)]

    # ---- 물성, 난류, 중력 ----
    (out / "constant/transportProperties").write_text(head("dictionary", "transportProperties") + """
transportModel Newtonian;
nu 1.5e-05;
beta 3e-03;
TRef 291.15;
Pr 0.71;
Prt 0.85;
""", encoding="utf-8")
    (out / "constant/turbulenceProperties").write_text(head("dictionary", "turbulenceProperties") + """
simulationType RAS;
RAS { RASModel kEpsilon; turbulence on; printCoeffs on; }
""", encoding="utf-8")
    g = "(0 0 0)" if a.no_buoyancy else "(0 0 -9.81)"
    (out / "constant/g").write_text(head("uniformDimensionedVectorField", "g", "constant") + f"\ndimensions [0 1 -2 0 0 0 0];\nvalue {g};\n", encoding="utf-8")

    # ---- 랙 원천항: 속도를 정해 둔 값으로 붙잡고(세게 당김), 같은 영역에 일정한 발열 ----
    # 랙 = 세게 막는 다공질(Darcy, 옆 방향 d_cross는 더 크게) + 목표 속도에서 저항과 균형을 이루는 일정한 힘(vectorSemiImplicitSource, 명시적)
    D_FLOW, D_CROSS = a.dflow, a.dflow * 20.0  # 1/m^2. 압력 손실 = nu*d*u*깊이
    NU = 1.5e-05  # transportProperties의 nu와 같게 둔다. 힘 = nu*d*목표속도: 목표 속도에서 저항과 정확히 균형(미리 계산한 힘)
    fo = head("dictionary", "fvOptions", "constant") + "\n"
    for i, (r, rg, flux) in enumerate(zip(hall["racks"], hall_g["racks"], lay.rack_flux)):
        axis, sign = r["front"]
        # 랙 영역은 칸 단위로 반올림된다(7.5 cm 칸이면 0.6 x 1.0 x 2.0 m 랙이 0.6 x 1.05 x 2.025 m). 발열은 실제 영역 부피로,
        # 목표 속도는 실제 단면적으로 나눠 랙 1기의 열(kW)과 바람 양(m3/s)이 격자와 상관없이 같게 한다(V3, 2026-12-01).
        # 칸이 랙 크기에 맞는 10 cm에서는 예전 식(P/(rho cp q) * V_RACK/1.0 m, 속도 V_RACK)과 같은 값이다.
        # 7.5 cm에서는 바닥판 윗면(80 cm)이 칸 가운데에 걸려 랙 영역 맨 아래 층이 바닥판 고체로 빠진다(28층 중 27층만 남음).
        # 그래서 부피와 단면적은 고체가 아닌 칸만 센다. 세지 않으면 열과 바람이 27/28(96.4 %)만 들어간다(V3, 2026-12-03).
        xs, xe, ys, ye, zs, ze = voxel(rg, dx, lay.shape)
        nfluid = int((~solid_only[xs:xe, ys:ye, zs:ze]).sum())
        zone_vol = nfluid * dx ** 3
        zone_area = zone_vol / ((xe - xs, ye - ys, ze - zs)[axis] * dx)
        tgt = [0.0, 0.0, 0.0]; tgt[axis] = -sign * flux / zone_area
        # 열은 앞면 쪽 heat_gap을 뺀 칸에만(--rack-heat-gap). 이때도 고체가 아닌 칸의 부피로 나눠 랙 1기의 열이 같게 한다
        hxs, hxe, hys, hye, hzs, hze = rack_heat_box(rg, r["front"], dx, lay.shape, heat_gap)
        heat_vol = int((~solid_only[hxs:hxe, hys:hye, hzs:hze]).sum()) * dx ** 3
        rate = rack_kw[i] / (h.RHO_CP * heat_vol)  # K/s
        z = f"rack_{i+1:02d}"
        zones = [z] + ([f"{z}_front"] if rack_front_box(rg, r["front"], dx, lay.shape, heat_gap) else [])
        for zz in zones:
            fo += f"""{zz}_por
{{
    type explicitPorositySource; active yes;
    explicitPorositySourceCoeffs
    {{
        selectionMode cellZone; cellZone {zz}; type DarcyForchheimer;
        DarcyForchheimerCoeffs
        {{
            d d [0 -2 0 0 0 0 0] ({D_CROSS:g} {D_FLOW:g} {D_CROSS:g});
            f f [0 -1 0 0 0 0 0] (0 0 0);
            coordinateSystem {{ type cartesian; origin (0 0 0); coordinateRotation {{ type axesRotation; e1 (1 0 0); e2 (0 1 0); }} }}
        }}
    }}
}}
{zz}_flow
{{
    type vectorSemiImplicitSource; active yes;
    vectorSemiImplicitSourceCoeffs {{ selectionMode cellZone; cellZone {zz}; volumeMode specific; injectionRateSuSp {{ U ({vec([NU * D_FLOW * t for t in tgt])} 0); }} }}
}}
"""
        fo += f"""{z}_heat
{{
    type scalarSemiImplicitSource; active yes;
    scalarSemiImplicitSourceCoeffs {{ selectionMode cellZone; cellZone {z}; volumeMode specific; injectionRateSuSp {{ T ({rate:.6g} 0); }} }}
}}
"""
    if plenum:
        # 천공 타일: 열린 비율 25 %인 판의 압력 손실 계수 K ≈ ((1/σ)(1 + 0.707 √(1−σ)) − 1)²를 바닥판 두께로 나눈 Forchheimer 계수(관성 저항)
        sig = plenum["open_ratio"]
        k_loss = ((1.0 / sig) * (1.0 + 0.707 * (1.0 - sig) ** 0.5) - 1.0) ** 2
        f_tile = k_loss / (plenum["floor_cm"] / 100.0)
        fo += f"""tiles_por
{{
    type explicitPorositySource; active yes;
    explicitPorositySourceCoeffs
    {{
        selectionMode cellZone; cellZone tiles; type DarcyForchheimer;
        DarcyForchheimerCoeffs
        {{
            d d [0 -2 0 0 0 0 0] (0 0 0);
            f f [0 -1 0 0 0 0 0] ({f_tile * 20:.6g} {f_tile * 20:.6g} {f_tile:.6g});
            coordinateSystem {{ type cartesian; origin (0 0 0); coordinateRotation {{ type axesRotation; e1 (1 0 0); e2 (0 1 0); }} }}
        }}
    }}
}}
"""
    for zone, plates, sg in (("cac_roof", cac_roofs, CAC_ROOF_OPEN), ("ceil_cold", ceil_cold, CEIL_COLD_OPEN)):
        if not plates:
            continue
        # 틈 있는 판(CAC 지붕, 천장 회수 HAC의 냉기 통로 천장): 열린 비율 sg(가상 값)인 판의 손실 계수 K를 칸 두께로 나눈 Forchheimer 계수. 모든 방향으로 같게
        k_roof = ((1.0 / sg) * (1.0 + 0.707 * (1.0 - sg) ** 0.5) - 1.0) ** 2
        f_roof = k_roof / dx
        fo += f"""{zone}_por
{{
    type explicitPorositySource; active yes;
    explicitPorositySourceCoeffs
    {{
        selectionMode cellZone; cellZone {zone}; type DarcyForchheimer;
        DarcyForchheimerCoeffs
        {{
            d d [0 -2 0 0 0 0 0] (0 0 0);
            f f [0 -1 0 0 0 0 0] ({f_roof:.6g} {f_roof:.6g} {f_roof:.6g});
            coordinateSystem {{ type cartesian; origin (0 0 0); coordinateRotation {{ type axesRotation; e1 (1 0 0); e2 (0 1 0); }} }}
        }}
    }}
}}
"""
    if plenum and plenum.get("pedestal_pitch_cm"):
        # 받침 기둥: 간격 p, 폭 w인 기둥 숲의 수평 항력 F = ½ρ Cd (w/p²)|u|u → Forchheimer f = Cd w / p² (Cd = 1.2, 각기둥 대략값). 수직은 0
        f_ped = 1.2 * (plenum["pedestal_width_cm"] / 100.0) / (plenum["pedestal_pitch_cm"] / 100.0) ** 2
        fo += f"""pedestals_por
{{
    type explicitPorositySource; active yes;
    explicitPorositySourceCoeffs
    {{
        selectionMode cellZone; cellZone pedestals; type DarcyForchheimer;
        DarcyForchheimerCoeffs
        {{
            d d [0 -2 0 0 0 0 0] (0 0 0);
            f f [0 -1 0 0 0 0 0] ({f_ped:.6g} {f_ped:.6g} 0);
            coordinateSystem {{ type cartesian; origin (0 0 0); coordinateRotation {{ type axesRotation; e1 (1 0 0); e2 (0 1 0); }} }}
        }}
    }}
}}
"""
    (out / "constant/fvOptions").write_text(fo, encoding="utf-8")

    # ---- 초기값과 경계 ----
    def field(cls, obj, dims, internal, bounds, loc="0"):
        b = "".join(f"    {n}\n    {{\n{body}\n    }}\n" for n, body in bounds.items())
        return head(cls, obj, loc) + f"\ndimensions {dims};\ninternalField {internal};\nboundaryField\n{{\n{b}}}\n"

    walls = ("floor", "ceiling", "fixedWalls", "solidWalls")
    inlets = [] if plenum else [f"vents_c{c}" for c in range(lay.n_cold)]
    inlets += [n for n, _ in crac_sup]
    inlet_q = {**{f"vents_c{c}": vent_q[c] for c in range(len(vent_q))}, **dict(crac_sup)}
    outs = [n for n, _ in crac_ret]
    uvals = {}
    for w in walls:
        uvals[w] = "        type noSlip;"
    for nm in inlets:
        uvals[nm] = f"        type flowRateInletVelocity;\n        volumetricFlowRate {inlet_q[nm]:.4f};\n        value uniform (0 0 0);"
    for n, qq in crac_ret:
        uvals[n] = f"        type flowRateInletVelocity;\n        volumetricFlowRate {-round(qq, 4):.4f};\n        value uniform (0 0 0);"
    (out / "0.orig/U").write_text(field("volVectorField", "U", "[0 1 -1 0 0 0 0]", "uniform (0 0 0)", uvals), encoding="utf-8")

    pv = {n: "        type fixedFluxPressure;\n        value uniform 0;" for n in (*walls, *inlets, *outs)}
    (out / "0.orig/p_rgh").write_text(field("volScalarField", "p_rgh", "[0 2 -2 0 0 0 0]", "uniform 0", pv), encoding="utf-8")
    (out / "0.orig/p").write_text(field("volScalarField", "p", "[0 2 -2 0 0 0 0]", "uniform 0", {n: "        type calculated;\n        value uniform 0;" for n in (*walls, *inlets, *outs)}), encoding="utf-8")

    tv = {w: "        type zeroGradient;" for w in walls}
    for nm in inlets:
        tv[nm] = f"        type fixedValue;\n        value uniform {t_sup + 273.15};"
    for n in outs:
        tv[n] = "        type zeroGradient;"
    (out / "0.orig/T").write_text(field("volScalarField", "T", "[0 0 0 1 0 0 0]", f"uniform {t_init + 273.15}", tv), encoding="utf-8")

    kv = {w: "        type kqRWallFunction;\n        value uniform 0.05;" for w in walls}
    for nm in inlets:
        kv[nm] = "        type turbulentIntensityKineticEnergyInlet;\n        intensity 0.05;\n        value uniform 0.05;"
    for n in outs:
        kv[n] = "        type zeroGradient;"
    (out / "0.orig/k").write_text(field("volScalarField", "k", "[0 2 -2 0 0 0 0]", "uniform 0.05", kv), encoding="utf-8")
    ev = {w: "        type epsilonWallFunction;\n        value uniform 0.05;" for w in walls}
    for nm in inlets:
        ev[nm] = "        type turbulentMixingLengthDissipationRateInlet;\n        mixingLength 0.05;\n        value uniform 0.05;"
    for n in outs:
        ev[n] = "        type zeroGradient;"
    (out / "0.orig/epsilon").write_text(field("volScalarField", "epsilon", "[0 2 -3 0 0 0 0]", "uniform 0.05", ev), encoding="utf-8")
    nv = {w: "        type nutkWallFunction;\n        value uniform 0;" for w in walls}
    for n in (*inlets, *outs):
        nv[n] = "        type calculated;\n        value uniform 0;"
    (out / "0.orig/nut").write_text(field("volScalarField", "nut", "[0 2 -1 0 0 0 0]", "uniform 0", nv), encoding="utf-8")
    av = {w: "        type alphatJayatillekeWallFunction;\n        Prt 0.85;\n        value uniform 0;" for w in walls}
    for n in (*inlets, *outs):
        av[n] = "        type calculated;\n        value uniform 0;"
    (out / "0.orig/alphat").write_text(field("volScalarField", "alphat", "[0 2 -1 0 0 0 0]", "uniform 0", av), encoding="utf-8")

    # ---- 수치 방식과 제어 ----
    if a.scheme == "upwind":
        div_u, div_t = "bounded Gauss upwind", "bounded Gauss upwind"
    else:
        div_u, div_t = "bounded Gauss linearUpwind grad(U)", "bounded Gauss limitedLinear 1"
    (out / "system/fvSchemes").write_text(head("dictionary", "fvSchemes", "system") + f"""
ddtSchemes {{ default steadyState; }}
gradSchemes {{ default Gauss linear; }}
divSchemes
{{
    default none;
    div(phi,U) {div_u};
    div(phi,T) {div_t};
    div(phi,k) bounded Gauss upwind;
    div(phi,epsilon) bounded Gauss upwind;
    div((nuEff*dev2(T(grad(U))))) Gauss linear;
}}
laplacianSchemes {{ default Gauss linear corrected; }}
interpolationSchemes {{ default linear; }}
snGradSchemes {{ default corrected; }}
wallDist {{ method meshWave; }}
""", encoding="utf-8")
    # 기본(기준 사례): 이완 U 0.7. --conservative(샘플 40개 배치): 줄별 전력이 다르면 초반에 발산(FPE)해서 이완을 낮추고, 압력 잔차 기준을 1e-3으로 둔다(1e-4에서 4e-4로 멈춤)
    if a.conservative:
        relax_f, relax_e, p_res = "0.2", ("0.5", "0.8", "0.5"), "1e-3"
    else:
        relax_f, relax_e, p_res = "0.3", ("0.7", "0.9", "0.7"), "1e-4"
    (out / "system/fvSolution").write_text((head("dictionary", "fvSolution", "system") + """
solvers
{
    p_rgh { solver GAMG; smoother GaussSeidel; tolerance 1e-08; relTol 0.05; }
    "(U|T|k|epsilon)" { solver smoothSolver; smoother symGaussSeidel; tolerance 1e-08; relTol 0.1; }
}
SIMPLE
{
    nNonOrthogonalCorrectors 0;
    pRefCell 0;
    pRefValue 0;
    residualControl { p_rgh @PRES@; U 1e-5; T 1e-6; "(k|epsilon)" 1e-5; }
}
relaxationFactors
{
    fields { p_rgh @RF@; }
    equations { U @RU@; T @RT@; "(k|epsilon)" @RK@; }
}
""").replace("@PRES@", p_res).replace("@RF@", relax_f).replace("@RU@", relax_e[0]).replace("@RT@", relax_e[1]).replace("@RK@", relax_e[2]), encoding="utf-8")
    (out / "system/controlDict").write_text(head("dictionary", "controlDict", "system") + f"""
application buoyantBoussinesqSimpleFoam;
startFrom latestTime;
startTime 0;
stopAt endTime;
endTime {a.iters};
deltaT 1;
writeControl timeStep;
writeInterval {a.iters};
purgeWrite 1;
writeFormat ascii;
writePrecision 7;
timeFormat general;
timePrecision 6;
runTimeModifiable false;
""", encoding="utf-8")
    (out / "system/decomposeParDict").write_text(head("dictionary", "decomposeParDict", "system") + "\nnumberOfSubdomains 16;\nmethod hierarchical;\nhierarchicalCoeffs { n (2 4 2); order xyz; }\n", encoding="utf-8")
    # 랙 열이 들어가는 칸(랙 번호, 아니면 -1). 받은 흐름으로 온도를 다시 푸는 우리 계산(precise.py)이 같은 칸에 열을 넣는다(V4)
    heat_id = np.full(lay.shape, -1, dtype=np.int16)
    for i, (r, rg) in enumerate(zip(hall["racks"], hall_g["racks"])):
        hxs, hxe, hys, hye, hzs, hze = rack_heat_box(rg, r["front"], dx, lay.shape, heat_gap)
        heat_id[hxs:hxe, hys:hye, hzs:hze] = i
    heat_id[solid_only] = -1
    np.savez_compressed(out / "case_voxels.npz", shape=np.array(lay.shape), dx=dx, solid=np.packbits(solid_only.ravel(order="F")),
                        heat_id=heat_id.ravel(order="F"))
    meta = {
        "scenario": a.scenario or fail, "fail": fail, "scene": str(scene), "racks": len(hall["racks"]), "vent_supply_m3s_per_cold_aisle": [round(x, 3) for x in vent_q], "dx": dx, "cells_total": int(np.prod(lay.shape)), "cells_fluid": int(lay.fluid.sum()),
        "crac_return_m3s": {n: round(float(x), 3) for n, x in zip(names, q)}, "supply_m3s": round(supply, 3),
        "open_roofs": sorted(open_names), "ceil_cold_open": CEIL_COLD_OPEN if ceil_cold else None, "rack_plates": rack_plates, "rack_heat_gap_m": heat_gap, "power_kw": a.power, "total_power_kw": float(sum(rack_kw)), "fan": {n: float(v) for n, v in zip(names, fan)}, "sample": spec["id"] if spec else None, "buoyancy": not a.no_buoyancy, "conservative_relaxation": a.conservative, "scheme": a.scheme, "v_rack_ms": h.V_RACK,
        "darcy_d_flow_1_m2": D_FLOW, "darcy_d_cross_1_m2": D_CROSS,
        "plenum": plenum, "z_off_cm": z_off, "t_supply_c": t_sup, "crac_supply_m3s": dict(crac_sup) if plenum else None,
    }
    import json
    (out / "case_layout.json").write_text(json.dumps(hall, ensure_ascii=False, default=float), encoding="utf-8")
    (out / "case_meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    if tmp_scene is not None:
        tmp_scene.unlink(missing_ok=True)
    print(json.dumps(meta, ensure_ascii=False))


if __name__ == "__main__":
    main()
