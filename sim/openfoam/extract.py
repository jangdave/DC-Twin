"""OpenFOAM 결과(마지막 시각의 T, U)에서 랙 입구 온도를 뽑아 CSV로 저장한다. WSL의 python3(numpy)로 실행한다.

이 설치(Ubuntu 패키지 v1912)는 함수 객체(probes, postProcess)가 'sha1' 오류로 죽어서 쓰지 못했다. 그래서 결과 파일을 직접 읽는다.
메시는 한 덩어리 격자에서 고체 칸만 뺀 것이라, 남은 칸의 순서 = 원래 칸 순서(x가 가장 빠름)에서 고체를 뺀 순서다(case_voxels.npz).

사용: python3 extract.py <실행 폴더> <결과 CSV 접두(예: .../rack_inlet_normal)> [layout.json 경로]
 - <접두>.csv           : 열 rack_id,temp_c  (센서 앵커 Sensor_TEMP_IN이 들어 있는 칸의 온도. 우리 솔버가 읽는 칸과 같음)
 - <접두>_front_mean.csv: 랙 앞면 바로 앞 한 겹(칸 한 줄 x 높이 0~2 m)의 평균 온도
 - <접두>_summary.json  : 평균, 최대, 줄 끝/가운데, 랙 안 속도, 에너지 수지 등
"""
import json
import os
import sys
from pathlib import Path

import numpy as np

run = Path(sys.argv[1]); prefix = Path(sys.argv[2])
layout = Path(sys.argv[3]) if len(sys.argv) > 3 else (run / "case_layout.json" if (run / "case_layout.json").exists() else Path(__file__).resolve().parents[2] / "experiments" / "openfoam_baseline" / "layout.json")
hall = json.loads(layout.read_text(encoding="utf-8"))
vox = np.load(run / "case_voxels.npz")
shape = tuple(int(v) for v in vox["shape"]); dx = float(vox["dx"])
solid = np.unpackbits(vox["solid"])[: int(np.prod(shape))].astype(bool).reshape(shape, order="F")
keep = ~solid
nx, ny, nz = shape


def rng(lo_cm, hi_cm, n):
    """cm 범위를 칸 번호 범위로(sim/thermal/dct_thermal/hall60_sim.py의 rng와 같은 식. WSL python3에서 돌아 가져오지 않고 옮겨 적음)."""
    i0 = int(np.floor(lo_cm / 100.0 / dx + 1e-6))
    i1 = max(i0 + 1, int(np.ceil(hi_cm / 100.0 / dx - 1e-6)))
    return max(0, i0), min(n, i1)


def latest():
    # 환경변수 EXTRACT_TIME이 있으면 그 시각(중간 저장 시각의 값 흔들림 확인, preflight.sh), 없으면 마지막 시각
    if os.environ.get("EXTRACT_TIME"):
        return run / os.environ["EXTRACT_TIME"]
    ts = [d for d in run.iterdir() if d.is_dir() and d.name.replace(".", "").isdigit() and d.name != "0"]
    return max(ts, key=lambda d: float(d.name))


def read_field(path, vector=False):
    lines = path.read_text().splitlines()
    for i, l in enumerate(lines):
        if l.startswith("internalField"):
            if "uniform" in l and "nonuniform" not in l:
                raise RuntimeError("uniform field: " + l)
            n = int(lines[i + 1])
            body = lines[i + 3: i + 3 + n]
            if vector:
                return np.array([[float(x) for x in b.strip("()").split()] for b in body])
            return np.array([float(b) for b in body])
    raise RuntimeError("internalField not found")


tdir = latest()
T = read_field(tdir / "T") - 273.15
U = read_field(tdir / "U", vector=True)
assert len(T) == int(keep.sum()), (len(T), int(keep.sum()))
kf = keep.ravel(order="F")                         # OpenFOAM 칸 순서: x가 가장 빠름(Fortran 순서)
Tf = np.full(kf.size, np.nan); Tf[kf] = T
Tg = Tf.reshape(shape, order="F")                  # (x, y, z) 칸 배열. 고체 칸은 NaN
Ug = np.full(shape + (3,), np.nan)
for c in range(3):
    Uf = np.full(kf.size, np.nan); Uf[kf] = U[:, c]
    Ug[..., c] = Uf.reshape(shape, order="F")

_meta0 = json.loads((run / "case_meta.json").read_text(encoding="utf-8")) if (run / "case_meta.json").exists() else {}
ZOFF = float(_meta0.get("z_off_cm") or 0.0)  # 이중 바닥이면 계산 좌표의 z가 바닥 아래 공간만큼 올라가 있다(docs/33)
anch = {a["equipment"]: (a["pos_cm"][0], a["pos_cm"][1], a["pos_cm"][2] + ZOFF) for a in hall["anchors"] if a["metric"] == "temp_in"}
racks = hall["racks"]
ids, t_anchor, t_front, v_rack, t_back = [], [], [], [], []
for r in racks:
    ax, ay, az = anch[r["name"]]
    i, j, k = (int(np.floor(c / 100 / dx + 1e-6)) for c in (ax, ay, az))  # 225 cm / 7.5 cm = 29.999...가 29로 떨어지지 않게
    t_anchor.append(Tg[i, j, k])
    (x0, y0, z0), (x1, y1, z1) = r["min"], r["max"]
    axis, sign = r["front"]
    # 랙 영역 칸 범위는 사례 생성기(gen_case.py의 voxel = hall60_sim.rng)와 같게 잡는다. 반올림으로 잡으면 칸이 랙 크기에 맞지 않는
    # 7.5 cm 격자에서 "앞면 바로 앞 칸"이 랙 영역 안 첫 칸이 된다(V3, 2026-12-03). 10 cm에서는 두 방식이 같은 칸을 고른다.
    xs, xe = rng(x0, x1, nx); ys, ye = rng(y0, y1, ny); zs, ze = rng(z0 + ZOFF, z1 + ZOFF, nz)
    jf = ye if sign > 0 else ys - 1      # 앞면 바로 앞 칸 줄
    jb = ys - 1 if sign > 0 else ye      # 뒷면 바로 뒤 칸 줄
    t_front.append(np.nanmean(Tg[xs:xe, jf, zs:ze]))
    t_back.append(np.nanmean(Tg[xs:xe, jb, zs:ze]))
    v_rack.append(float(np.nanmean(-sign * Ug[xs:xe, ys:ye, zs:ze, 1])))
    ids.append(r["name"])
t_anchor = np.array(t_anchor); t_front = np.array(t_front); t_back = np.array(t_back); v_rack = np.array(v_rack)

prefix.parent.mkdir(parents=True, exist_ok=True)
Path(str(prefix) + ".csv").write_text("rack_id,temp_c\n" + "".join(f"{i},{t:.3f}\n" for i, t in zip(ids, t_anchor)), encoding="utf-8")
Path(str(prefix) + "_front_mean.csv").write_text("rack_id,temp_c\n" + "".join(f"{i},{t:.3f}\n" for i, t in zip(ids, t_front)), encoding="utf-8")

per_row = 10
pos = np.array([(int(i.split("_")[1]) - 1) % per_row for i in ids])  # 랙 이름 번호로 줄 안 위치를 구한다(랙을 뺀 배치도 처리)
end = (pos == 0) | (pos == per_row - 1); mid = ~end
meta = json.loads((run / "case_meta.json").read_text(encoding="utf-8"))
# 에너지 수지: CRAC 회수구 바로 앞 칸의 온도로 빠져나가는 열을 계산한다
out_kw = 0.0
for c in hall["cracs"]:
    q = meta["crac_return_m3s"][c["name"]]
    if q <= 0:
        continue
    (x0, y0, z0), (x1, y1, z1) = c["min"], c["max"]
    axis, sign = c["front"]
    ys, ye = int(round(y0 / 100 / dx)), int(round(y1 / 100 / dx))
    xs, xe = int(round(x0 / 100 / dx)), int(round(x1 / 100 / dx))
    xi = xe if sign > 0 else xs - 1
    r0, r1 = c.get("return_z_cm", (10.0, 190.0))  # 회수구 높이(cm, 바닥에서, docs/35)
    k0, k1 = int(round((r0 + ZOFF) / 100 / dx)), int(round((r1 + ZOFF) / 100 / dx))
    if c.get("return_face") == "top":  # 윗면 회수: 공조기(또는 연장 덕트) 위 칸
        tret = np.nanmean(Tg[xs:xe, ys:ye, k0:k1])
    else:
        tret = np.nanmean(Tg[xi, ys:ye, k0:k1])
    out_kw += 1.2 * q * (tret - float(meta.get("t_supply_c", 18.0)))  # 급기 온도 기준(사례마다 다를 수 있다, docs/32 V2)
summary = {
    "result_time": tdir.name, "dx_m": dx,
    "rack_inlet_anchor_C": {"min": round(float(t_anchor.min()), 2), "mean": round(float(t_anchor.mean()), 2), "max": round(float(t_anchor.max()), 2),
                            "end_racks_mean": round(float(t_anchor[end].mean()), 2), "middle_racks_mean": round(float(t_anchor[mid].mean()), 2)},
    "rack_inlet_front_layer_mean_C": {"min": round(float(t_front.min()), 2), "mean": round(float(t_front.mean()), 2), "max": round(float(t_front.max()), 2),
                                      "end_racks_mean": round(float(t_front[end].mean()), 2), "middle_racks_mean": round(float(t_front[mid].mean()), 2)},
    "hottest_inlet_racks": [ids[i] for i in np.argsort(-t_anchor)[:5]],
    "rack_through_speed_ms": {"target": meta.get("v_rack_ms", 0.8), "mean": round(float(v_rack.mean()), 3), "min": round(float(v_rack.min()), 3), "max": round(float(v_rack.max()), 3)},
    "rack_exhaust_front_to_back_rise_C_mean": round(float((t_back - t_front).mean()), 2),
    "energy_balance_kW": {"rack_heat_in": meta.get("total_power_kw", meta["power_kw"] * len(ids)), "carried_out_by_crac_returns": round(out_kw, 1)},
    "T_all_cells_C": {"min": round(float(np.nanmin(Tg)), 2), "max": round(float(np.nanmax(Tg)), 2)},
}
Path(str(prefix) + "_summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
print(json.dumps(summary, ensure_ascii=False, indent=1))
