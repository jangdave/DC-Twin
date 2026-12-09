"""OpenFOAM 사례 생성기(sim/openfoam/gen_case.py)의 랙 원천항이 격자와 상관없이 랙 전력(kW)과 바람 양(m3/s)을 지키는지.

7.5 cm 칸에서는 0.6 x 1.0 x 2.0 m 랙이 칸 단위로 반올림되어 0.6 x 1.05 x 2.1 m 영역이 된다. 예전에는 발열을 "깊이 1.0 m"로 가정해
부피당 값으로 넣어 열이 10 % 더 들어갔다(V3 첫 계산, 2026-12-01). 그 뒤에는 영역 맨 아래·맨 위 층 일부가 바닥판 등 고체와 겹쳐 계산에서 빠지는데
이를 세지 않아 열과 바람이 27/28만 들어갔다(V3 두 번째 계산, 2026-12-03). 그래서 계산에 남는 칸(고체 제외)으로 확인한다.
랙 판(--rack-plates, V4)을 넣으면 랙 영역 맨 위 한 층과 줄 끝 옆면 한 줄이 고체가 되는데, 이때도 랙 1기의 열과 바람은 같아야 한다.
랙 앞면 쪽 열 빼기(--rack-heat-gap, V4)를 켜면 열은 앞쪽 칸을 뺀 영역에만 들어가는데, 이때도 랙 1기의 열은 같아야 한다.
사례만 만들고 계산은 하지 않는다(몇 초).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]  # 저장소
sys.path.insert(0, str(ROOT / "sim" / "thermal"))
sys.path.insert(0, str(ROOT / "sim" / "openfoam"))
from dct_thermal import hall60_sim as hs  # noqa: E402

SCENE = ROOT / "usd" / "scenes" / "hall01.usda"
pytestmark = pytest.mark.skipif(not SCENE.exists(), reason="hall01.usda 없음")

NU_D_FLOW = 1.5e-05 * 2.0e7  # gen_case.py의 NU * D_FLOW(기본 --dflow): 힘 = NU * D_FLOW * 목표 속도


def make_case(tmp_path: Path, dx: float, plates: bool = False, gap: float = 0.0) -> Path:
    import gen_case

    out = tmp_path / f"dx{dx}_{int(plates)}_{gap}"
    old_argv, old_dx = sys.argv, hs.DX
    sys.argv = ["gen_case.py", "--scenario", "normal", "--dx", str(dx), "--out", str(out), "--scene", str(SCENE)] + (["--rack-plates"] if plates else []) + (["--rack-heat-gap", str(gap)] if gap else [])
    try:
        gen_case.main()
    finally:
        sys.argv, hs.DX = old_argv, old_dx  # 다른 시험이 쓰는 모듈 전역 격자 크기를 되돌린다
    return out


@pytest.mark.parametrize("dx,plates,gap", [(0.10, False, 0.0), (0.075, False, 0.0), (0.10, True, 0.0), (0.075, True, 0.0), (0.10, True, 0.3), (0.075, True, 0.3)])
def test_rack_heat_and_flow_do_not_depend_on_grid(tmp_path, dx, plates, gap):
    case = make_case(tmp_path, dx, plates, gap)
    assert json.loads((case / "case_meta.json").read_text(encoding="utf-8"))["rack_heat_gap_m"] == gap
    assert json.loads((case / "case_meta.json").read_text(encoding="utf-8"))["rack_plates"] is plates
    meta = json.loads((case / "case_meta.json").read_text(encoding="utf-8"))
    hall = json.loads((case / "case_layout.json").read_text(encoding="utf-8"))
    fo = (case / "constant" / "fvOptions").read_text(encoding="utf-8")
    # 원천항: (영역 이름, 열 K/s) 와 랙 영역 rack_NN의 힘. 앞면 쪽 열 없는 영역 rack_NN_front에도 같은 힘이 있어야 한다
    heat_src = [(z, float(v)) for z, v in re.findall(r"cellZone (\w+); volumeMode specific; injectionRateSuSp \{ T \(([0-9.eE+-]+) 0\)", fo)]
    force_src = {z: [float(v) for v in m.split()] for z, m in re.findall(r"cellZone (\w+); volumeMode specific; injectionRateSuSp \{ U \(\(([^)]*)\) 0\)", fo)}
    racks = hall["racks"]
    assert len(heat_src) == len(racks) == 60
    forces = [force_src[f"rack_{i + 1:02d}"] for i in range(60)]
    if gap:
        assert all(force_src[f"rack_{i + 1:02d}_front"] == forces[i] for i in range(60))

    z_off = meta.get("z_off_cm") or 0.0
    vox = np.load(case / "case_voxels.npz")
    shape = tuple(int(v) for v in vox["shape"])
    # OpenFOAM이 subsetMesh로 빼는 고체 칸(topoSetDict.solid와 같은 상자). 랙 영역 중 이 칸은 계산에서 사라진다
    solid = np.unpackbits(vox["solid"])[: int(np.prod(shape))].astype(bool).reshape(shape, order="F")
    hs.DX, old = dx, hs.DX
    try:
        heat, flows, cells, nfluid, top_open, side_cols = 0.0, [], set(), [], [], 0
        for r, f in zip(racks, forces):
            (x0, y0, z0), (x1, y1, z1) = r["min"], r["max"]
            # 사례가 랙 영역을 잡는 것과 같은 칸 범위(이중 바닥이면 z를 올린 위치에서)
            (xs, xe), (ys, ye), (zs, ze) = hs.rng(x0, x1, shape[0]), hs.rng(y0, y1, shape[1]), hs.rng(z0 + z_off, z1 + z_off, shape[2])
            n = (xe - xs, ye - ys, ze - zs)
            cells.add(n)
            fluid = ~solid[xs:xe, ys:ye, zs:ze]
            nfluid.append(int(fluid.sum()))
            top_open.append(int(fluid[:, :, -1].sum()))
            side_cols += int((~fluid[:, :, :-1]).all(axis=(1, 2)).sum())  # 옆판: x 방향 한 줄이 위에서 아래까지 모두 고체
            vol = int(fluid.sum()) * dx ** 3  # 계산에 실제로 남는 랙 영역 부피
            axis = r["front"][0]
            flows.append(max(abs(v) for v in f) / NU_D_FLOW * vol / (n[axis] * dx))
    finally:
        hs.DX = old

    if plates:
        # 랙 판: 맨 위 층은 모두 고체, 옆판은 분전반이 없는 동쪽 줄 끝 랙 6기에만(서쪽 끝은 분전반 RPP_*에 닿음)
        assert max(top_open) == 0
        assert side_cols == 6
        if dx == 0.10:
            assert sorted(set(nfluid)) == [5 * 10 * 19, 6 * 10 * 19]
    elif dx == 0.075:
        # 칸이 랙 크기에 맞지 않는 격자를 실제로 시험하는지: 영역(8 x 14 x 28 = 3,136칸)의 맨 아래·맨 위 층 일부가 바닥판 등 고체와 겹쳐
        # 계산에 남는 칸이 적다(Rack_01은 3,024칸, OpenFOAM 격자의 cellZone 칸 수와 같음을 확인. V3, 2026-12-03)
        assert cells == {(8, 14, 28)}
        assert max(nfluid) < 8 * 14 * 28
    else:
        assert cells == {(6, 10, 20)} and set(nfluid) == {6 * 10 * 20}  # 10 cm는 고체와 겹치는 칸이 없다(예전 식과 같은 값)
    # 영역을 OpenFOAM처럼 칸 중심이 상자 안인 칸으로 다시 만든다. OpenFOAM에서 한 칸은 cellZone 하나에만 속하므로
    # 겹치면 나중 영역이 비어 그 원천항이 0이 된다(2026-12-09 사전 점검에서 열이 0으로 들어감). 겹침이 없고 열이 실제 칸에 들어가는지 본다
    zones_txt = (case / "system" / "topoSetDict.zones").read_text(encoding="utf-8")
    owner = np.full(shape, -1, dtype=int); names = []
    tile_clash = []
    for name, kind, lo, hi in re.findall(r"name (\w+); type (\w+); action \w+; source boxToCell; sourceInfo \{ box \(([^)]*)\) \(([^)]*)\); \}", zones_txt):
        if kind != "cellZoneSet":
            continue
        if name not in names:
            names.append(name)
        k = names.index(name)
        lo = [float(v) for v in lo.split()]; hi = [float(v) for v in hi.split()]
        sl = tuple(slice(int(np.ceil(lo[a] / dx - 0.5 - 1e-9)), int(np.floor(hi[a] / dx - 0.5 + 1e-9)) + 1) for a in range(3))
        sub = owner[sl]
        clash = (sub != -1) & (sub != k) & ~solid[sl]
        if name.startswith("rack_") or dx == 0.10:
            assert not clash.any(), f"cellZone {name}이 {sorted({names[i] for i in sub[clash]})}와 칸이 겹친다"
        else:
            # 7.5 cm만: 칸이 바닥판 윗면(80 cm)에 맞지 않아 랙 영역 맨 아래 층이 바닥 타일 칸과 겹친다(V3의 칸 어긋남, 실제 계산은 10 cm)
            tile_clash.append(int(clash.sum()))
        owner[sl] = np.where(sub == -1, k, sub)
    print("7.5 cm 타일-랙 겹친 칸", sum(tile_clash))
    for z, rate in heat_src:
        n_heat = int(((owner == names.index(z)) & ~solid).sum())
        heat += rate * hs.RHO_CP * n_heat * dx ** 3
    assert heat == pytest.approx(meta["total_power_kw"], rel=1e-4)
    if gap:
        # 앞쪽 0.3 m(10 cm 3칸, 7.5 cm 4칸)는 열 없는 영역 rack_NN_front
        ng = int(round(gap / dx))
        for k in (0, 10):  # 앞면 방향이 반대인 두 줄(Rack_01, Rack_11)
            r = racks[k]; axis, sign = r["front"]
            idx_f = np.argwhere(owner == names.index(f"rack_{k + 1:02d}_front"))[:, axis]
            idx_h = np.argwhere(owner == names.index(f"rack_{k + 1:02d}"))[:, axis]
            assert len(set(idx_f.tolist())) == ng  # 앞 영역 두께
            assert (idx_f.min() > idx_h.max()) if sign > 0 else (idx_f.max() < idx_h.min())  # 앞면 쪽에 있다
    else:
        assert not any(n.endswith("_front") for n in names)
    rack_q = hs.V_RACK * 0.6 * 2.0  # 랙 앞면 0.6 x 2.0 m, 속도 V_RACK(0.72 m3/s)
    assert np.allclose(flows, rack_q, rtol=1e-4)
