"""OpenFOAM 사례 생성기(sim/openfoam/gen_case.py)의 랙 원천항이 격자와 상관없이 랙 전력(kW)과 바람 양(m3/s)을 지키는지.

7.5 cm 칸에서는 0.6 x 1.0 x 2.0 m 랙이 칸 단위로 반올림되어 0.6 x 1.05 x 2.1 m 영역이 된다. 예전에는 발열을 "깊이 1.0 m"로 가정해
부피당 값으로 넣어 열이 10 % 더 들어갔다(V3 첫 계산, 2026-12-01). 그 뒤에는 영역 맨 아래·맨 위 층 일부가 바닥판 등 고체와 겹쳐 계산에서 빠지는데
이를 세지 않아 열과 바람이 27/28만 들어갔다(V3 두 번째 계산, 2026-12-03). 그래서 계산에 남는 칸(고체 제외)으로 확인한다.
랙 판(--rack-plates, V4)을 넣으면 랙 영역 맨 위 한 층과 줄 끝 옆면 한 줄이 고체가 되는데, 이때도 랙 1기의 열과 바람은 같아야 한다.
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


def make_case(tmp_path: Path, dx: float, plates: bool = False) -> Path:
    import gen_case

    out = tmp_path / f"dx{dx}_{int(plates)}"
    old_argv, old_dx = sys.argv, hs.DX
    sys.argv = ["gen_case.py", "--scenario", "normal", "--dx", str(dx), "--out", str(out), "--scene", str(SCENE)] + (["--rack-plates"] if plates else [])
    try:
        gen_case.main()
    finally:
        sys.argv, hs.DX = old_argv, old_dx  # 다른 시험이 쓰는 모듈 전역 격자 크기를 되돌린다
    return out


@pytest.mark.parametrize("dx,plates", [(0.10, False), (0.075, False), (0.10, True), (0.075, True)])
def test_rack_heat_and_flow_do_not_depend_on_grid(tmp_path, dx, plates):
    case = make_case(tmp_path, dx, plates)
    assert json.loads((case / "case_meta.json").read_text(encoding="utf-8"))["rack_plates"] is plates
    meta = json.loads((case / "case_meta.json").read_text(encoding="utf-8"))
    hall = json.loads((case / "case_layout.json").read_text(encoding="utf-8"))
    fo = (case / "constant" / "fvOptions").read_text(encoding="utf-8")
    rates = [float(x) for x in re.findall(r"injectionRateSuSp \{ T \(([0-9.eE+-]+) 0\)", fo)]
    forces = [[float(v) for v in m.split()] for m in re.findall(r"injectionRateSuSp \{ U \(\(([^)]*)\) 0\)", fo)]
    racks = hall["racks"]
    assert len(rates) == len(forces) == len(racks) == 60

    z_off = meta.get("z_off_cm") or 0.0
    vox = np.load(case / "case_voxels.npz")
    shape = tuple(int(v) for v in vox["shape"])
    # OpenFOAM이 subsetMesh로 빼는 고체 칸(topoSetDict.solid와 같은 상자). 랙 영역 중 이 칸은 계산에서 사라진다
    solid = np.unpackbits(vox["solid"])[: int(np.prod(shape))].astype(bool).reshape(shape, order="F")
    hs.DX, old = dx, hs.DX
    try:
        heat, flows, cells, nfluid, top_open, side_cols = 0.0, [], set(), [], [], 0
        for r, rate, f in zip(racks, rates, forces):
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
            heat += rate * hs.RHO_CP * vol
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
    assert heat == pytest.approx(meta["total_power_kw"], rel=1e-4)
    rack_q = hs.V_RACK * 0.6 * 2.0  # 랙 앞면 0.6 x 2.0 m, 속도 V_RACK(0.72 m3/s)
    assert np.allclose(flows, rack_q, rtol=1e-4)
