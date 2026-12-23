"""정확한 시뮬레이션 작업의 단계(precise.py): 팬 상태, 흐름 키, 평균 전력, 단계 연결(OpenFOAM과 Warp는 가짜로)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from dct_sensors import jobs, precise
from dct_sensors.config import Config
from dct_sensors.solvers import make_solver


def test_fan_states_follow_failures(manifest):
    c = jobs.validate_conditions({"fans": {"crac_02": 0.5}, "failures": [{"crac": "crac_01", "t": 60}, {"crac": "crac_03", "t": 60}, {"crac": "crac_04", "t": 120}]}, manifest)
    st = precise.fan_states(c)
    assert [t for t, _ in st] == [0, 60, 120]
    assert st[0][1]["crac_01"] == 1.0 and st[0][1]["crac_02"] == 0.5
    assert st[1][1]["crac_01"] == 0.0 and st[1][1]["crac_03"] == 0.0 and st[1][1]["crac_04"] == 1.0
    assert st[2][1]["crac_04"] == 0.0


def test_flow_key_and_names():
    a = precise.flow_key({"crac_01": 1.0, "crac_02": 0.0}, {"Rack_01": 7.5})
    assert a == precise.flow_key({"crac_02": 0.0, "crac_01": 1.0}, {"Rack_01": 7.5})
    assert a != precise.flow_key({"crac_01": 1.0, "crac_02": 0.0}, {"Rack_01": 7.6})
    assert precise.eq_name("crac_02") == "CRAC_02" and precise.eq_name("rack_15") == "Rack_15"


def test_case_version_changes_flow_key(monkeypatch):
    """OpenFOAM 사례 설정(V4: 랙 판, 천장 틈 판, 앞쪽 열 없음)이 바뀌면 저장해 둔 예전 흐름을 다시 쓰지 않는다."""
    assert precise.CASE_SPEC == {"rack_plates": True, "ceil_porous": True, "rack_heat_gap_m": 0.3}
    a = precise.flow_key({"crac_01": 1.0}, {"Rack_01": 7.5})
    monkeypatch.setattr(precise, "CASE_VERSION", "old")
    assert a != precise.flow_key({"crac_01": 1.0}, {"Rack_01": 7.5})


def test_warm_power_uses_flow_power():
    """예열은 흐름을 푼 랙 전력으로 한다(기준 전력으로 예열하면 기록 첫머리에 가짜 변화가 생긴다)."""
    flows = {(1.0,): {"meta": {"rack_kw": {"Rack_01": 7.28}}}}
    assert precise.warm_power(flows, ["rack_01", "rack_02"], 10.0) == [7.28, 10.0]
    assert precise.warm_power({}, ["rack_01"], 10.0) == [10.0]


def test_hall60_import_adds_thermal_path(monkeypatch):
    """웹 흐름은 CFDSolver보다 먼저 만들어지므로 새 프로세스에서도 dct_thermal을 찾아야 한다."""
    pytest.importorskip("warp")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if Path(p or ".").resolve() != precise.THERMAL])
    for m in [m for m in sys.modules if m.split(".")[0] == "dct_thermal"]:
        monkeypatch.delitem(sys.modules, m)
    assert precise._hall60().__name__ == "dct_thermal.hall60_sim"


def test_mean_rack_power_scales(manifest):
    cfg = Config()
    base = precise.mean_rack_power(manifest, cfg, jobs.validate_conditions({}, manifest))
    c = jobs.validate_conditions({"power": {"row:01": 1.2, "rack_02": 0.5}}, manifest)
    kw = precise.mean_rack_power(manifest, cfg, c)
    assert kw["Rack_01"] == pytest.approx(base["Rack_01"] * 1.2, abs=2e-3)  # 두 값을 각각 소수 셋째 자리로 반올림
    assert kw["Rack_02"] == pytest.approx(base["Rack_02"] * 0.5, abs=2e-3)  # 랙 지정이 줄 지정보다 우선
    assert kw["Rack_04"] == base["Rack_04"]  # 2번 줄은 그대로
    assert all(cfg.power_base_min <= v <= cfg.power_base_max for v in base.values())


class FakeRunner:
    def __init__(self):
        self.calls = []

    def flow(self, fan, kw, progress, check, scene=None):
        self.calls.append(dict(fan))
        progress(0.5)
        check()
        progress(1.0)
        return "fake.npz", {"converged": len(self.calls) == 1, "iterations": 1500}


def test_precise_job_end_to_end_with_fakes(manifest, tmp_path):
    pytest.importorskip("pxr")
    runner = FakeRunner()
    seen = {}

    def factory(cond, flows, cfg):
        seen["flows"] = flows
        return make_solver("l0", manifest, cfg)

    mgr = jobs.JobManager(manifest, tmp_path, precise.make_stages(manifest, runner=runner, solver_factory=factory))
    try:
        j = mgr.submit({"duration": 60, "failures": [{"crac": "crac_01", "t": 30}]})
        end = time.time() + 30
        while mgr.status(j["id"])["state"] not in ("done", "failed") and time.time() < end:
            time.sleep(0.05)
        st = mgr.status(j["id"])
        assert st["state"] == "done", st["error"]
        assert len(runner.calls) == 2 and len(seen["flows"]) == 2  # 고장 전과 뒤, 팬 상태 2개
        assert any("수렴" in n for n in st["notes"])  # 두 번째 흐름은 수렴 못 함으로 표시
        rec = json.loads(mgr.result_path(j["id"]).read_text(encoding="utf-8"))
        assert rec["n"] >= 60 and rec["meta"]["job"]["precise"] is True
        folder = tmp_path / j["key"]
        assert (folder / "job.usda").exists() and (folder / "flows.json").exists()
    finally:
        mgr.stop()


def test_steady_runs_needed_uses_scene_key(manifest, tmp_path):
    """남은 시간 배수는 OpenFOAMRunner.flow와 같은 저장 키(장면 표시 포함)로 저장된 흐름을 찾는다(2026-11-13 재검토)."""
    cond = jobs.validate_conditions({"duration": 60, "failures": [{"crac": "crac_01", "t": 30}]}, manifest)
    count = precise.steady_runs_needed(manifest, tmp_path)
    assert count(cond) == 2.0
    cfg = precise.Config()
    cfg.t_supply = cond["supply"]
    kw = precise.mean_rack_power(manifest, cfg, cond)
    for _, fan in precise.fan_states(cond):
        (tmp_path / f"{precise.flow_key(fan, kw, precise.scene_tag(None))}.npz").write_bytes(b"")
    assert count(cond) == 0.0


def test_scene_tag_changes_with_geometry_not_materials(tmp_path):
    """흐름 저장 키의 장면 지문(docs/35): 재질(Looks)과 서버실 껍데기(Shell)만 바뀌면 같고, 격벽·장비 형상이 바뀌면 다르다.
    예전에는 바닥 아래 구성만 보아서 격벽과 공조기를 바꿔도 키가 같았다."""
    def scene(extent, rough):
        return f'''#usda 1.0
def Xform "DC" {{
    def Xform "Hall01" {{
        custom float dct:plenumDepthCm = 60
        def Scope "Looks" {{
            def Material "M" {{ float inputs:roughness = {rough} }}
        }}
        def Xform "Shell" {{
            def Mesh "Floor" {{ float3[] extent = [(0, 0, 0), (1, 1, {rough})] }}
        }}
        def Xform "Containment" {{
            def Mesh "HotAisle_01_SideN" {{ float3[] extent = [(0, 0, 200), ({extent}, 5, 320)] }}
        }}
    }}
}}
'''
    paths = []
    for i, (ext, r) in enumerate([(600, 0.4), (600, 0.5), (700, 0.4)]):
        p = tmp_path / f"s{i}.usda"
        p.write_text(scene(ext, r), encoding="utf-8")
        paths.append(precise.scene_tag(p).split(":")[1])
    assert paths[0] == paths[1]  # 재질과 껍데기만 다름
    assert paths[0] != paths[2]  # 격벽 형상이 다름
