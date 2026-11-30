"""L2 모델: L1(Warp 열 시뮬레이션)의 랙 입구 온도에 OpenFOAM 기준 답으로 배운 보정을 더하고, 95% 구간과 신뢰 등급을 붙인다.

보정 모델은 `sim/thermal/dct_thermal/predictor.py`의 `ResidualPredictor`다(근거와 한계: `experiments/results/E5_surrogate_residual_model.md`).
`model.pkl`이 있으면 읽고, 없으면 저장소의 OpenFOAM 학습 결과로 몇 초 안에 학습한다. scikit-learn과 Warp가 있는 환경에서 쓴다:

    cd experiments/omniverse_probe
    uv run --python 3.13 python -m dct_sensors --manifest ../../sim/out/sensor_manifest.json --scenario cooling_failure --solver l2 --time-scale 0 --out ../../sim/out/recordings/cooling_failure_l2.jsonl

동작
- 랙 입구(temp_in) 값만 보정한다. 출구, CRAC 온도, 전력, 팬 속도는 L1 그대로다.
- 매 단계의 조건(CRAC 팬 비율, 줄별 평균 전력)과 L1의 입구 온도, L1이 낸 유량 정보를 예측기에 넣는다.
- 보정 모델은 **정상 상태**(고장을 건 뒤 충분히 지난 값)로 배웠다. 시나리오가 바뀐 직후의 천천히 변하는 구간에서는 L1 값이 아직 정상 상태가 아니므로,
  그 값을 그대로 입력으로 쓴다. 보정량도 그에 맞춰 조금씩 변한다. 이 구간의 정확도는 따로 검증하지 않았다.
- 보정량(L2 - L1)은 시간 상수 `tau_s`(설정)의 1차 지연으로 바꾼다. 안 그러면 조건이 바뀐 순간 보정량이 한 번에 뛰어(실제로 고장 시점에 최고 입구 온도가 1초 만에 약 5도 올랐다) 온도가 순간이동한다.
- `estimates`에 센서 키별 `lower`, `upper`(95% 구간), `confidence`(ok, caution, low)를 둔다. 조건이 학습 범위 밖이면 L1 값을 그대로 쓰고 confidence를 `fallback`으로 한다.
- 시각화 목적이며 공학적 정확성을 주장하지 않는다. 보정은 OpenFOAM 10 cm 격자 결과를 흉내 낼 뿐이다.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

from .config import Config
from .manifest import Manifest
from .solvers import Controls

REPO = Path(__file__).resolve().parents[3]
# 줄 안에서 랙 하나가 줄 평균과 이만큼(kW) 넘게 다르면 그 줄의 신뢰 등급을 ok에서 caution으로 내린다(docs/30 H3).
# 학습 샘플은 줄 안의 랙 전력이 같다. 평소 랙마다 다른 기본 전력(6~8.5 kW)과 흔들림은 평균에서 약 1.5 kW 안이므로 그보다 넉넉히 잡는다.
RACK_SPREAD_KW = 4.0
# 급기 온도가 기준(18도)과 이만큼(도) 넘게 다르면 ok -> caution. 보정은 "온도장 전체가 같은 폭으로 이동한다"는 선형 가정으로 옮겨 쓰는데,
# V2(HAC, CAC)에서 급기 24도 - 18도 차이가 OpenFOAM 5.99~6.02도, 우리 계산 6.00도로 이 가정을 확인한 범위가 +6도까지다.
# 아래쪽(12도)은 계산하지 않았지만 같은 식이고 화면 범위(14도~)가 그 안이다. 25~27도는 확인하지 않았으므로 caution으로 둔다
SUPPLY_VERIFIED_DELTA = 6.0
# 천장 회수 HAC에서 급기가 랙이 빨아들이는 양보다 모자라면(새는 양이 이만큼(m3/s) 넘으면) 홀 전체의 신뢰 등급을 ok에서 caution으로 내린다.
# OpenFOAM 기준 사례는 이때 냉기 통로 천장 판을 열어 뜨거운 공기가 크게 오가고(u09: 순 0.65인데 약 8 m3/s가 27~29도로 내려옴),
# 우리 계산은 순 새는 양만 고르게 내보내 이 뜨거운 곳을 내지 못한다. 최종 장면 학습 사례 90개 중 이런 사례는 2개뿐이다
# (experiments/results/V2_unseen_conditions.md 3장). 0보다 조금 크게 잡아 계산 오차로 생기는 아주 작은 값은 무시한다.
LEAK_CAUTION_M3S = 0.01
SURROGATE_DIR = REPO / "experiments" / "surrogate_model"


class StaleModelError(SystemExit):
    """model.pkl이 지금 학습 데이터(samples.json)와 맞지 않는다."""


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_default_predictor(cac: bool = False):
    """model.pkl을 읽거나, 없으면 저장소의 학습 결과로 학습한다. 읽은 모델에는 출처(`provenance`)를 붙인다.

    cac=True(냉기 통로 격리 장면, docs/34 6장)면 CAC 결과(`surrogate_cac_final`, 최종 장면 2026-11-26)로 만든 `model_cac.pkl`을 쓴다. 장면마다 학습 데이터가 다르다.

    model.pkl은 저장소에 없다(gitignore). 학습 이력(`model.meta.json`, 저장소에 있음)의 samples.json 해시가 지금 samples.json과 다르면
    모델이 지금 데이터와 맞지 않으므로 거부한다(다시 학습한다: `cd experiments/surrogate_model && uv run python train_predictor.py`).
    지금 데이터로 일부러 옛 모델을 쓰려면 환경 변수 DCT_ALLOW_STALE_MODEL=1을 준다(녹화에 `stale: true`가 남는다).
    """
    if str(REPO / "sim" / "thermal") not in sys.path:
        sys.path.insert(0, str(REPO / "sim" / "thermal"))
    try:
        from dct_thermal import predictor as pr
        from dct_thermal import residual_model as rm
    except ImportError as exc:
        raise SystemExit(f"L2에는 scikit-learn이 필요하다(experiments/omniverse_probe 환경에서 실행): {exc}") from exc
    # 코드를 옮기기 전에 저장한 model.pkl은 모듈 이름 predictor로 클래스를 찾는다(docs/30 M12)
    sys.modules.setdefault("predictor", pr)
    sys.modules.setdefault("residual_model", rm)
    pkl = SURROGATE_DIR / ("model_cac.pkl" if cac else "model.pkl")
    data_dir = rm.DATA_CAC if cac else rm.DATA
    extras = rm.EXTRA_CAC if cac else rm.EXTRA_HAC  # 장면마다 더하는 추가 학습 샘플(docs/35 5장 2026-11-21부터 HAC도)
    import json
    import os

    samples_json = rm.BASE / "surrogate" / "samples.json"
    if pkl.exists():
        pred = pr.ResidualPredictor.load(pkl)
        meta_path = pkl.with_suffix(".meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
        prov = {"source": pkl.name, "model_sha256": _sha256(pkl), "containment": "cold" if cac else "hot"}
        if meta is None:
            prov.update({"history": None, "stale": None})  # 학습 이력이 없다: 어떤 데이터로 만들었는지 알 수 없다
        else:
            # 학습 데이터 폴더가 다르면(예: 이중 바닥 전 데이터 surrogate로 만든 모델) 지금 장면과 맞지 않는다
            # 입력(특징) 수가 다르면(2026-11-16 위치 특징 추가 전 모델) 예측할 수 없다. 추가 학습 샘플(rm.EXTRA_HAC, rm.EXTRA_CAC)도 명세와 결과 폴더가 맞아야 한다
            want = [(sj.name, dd.name) for sj, dd in extras]
            stale = (meta.get("samples_json_sha256") != _sha256(samples_json) or meta.get("data_dir", "surrogate") != data_dir.name
                     or meta.get("n_features") != len(rm.FEATURE_NAMES)
                     or [(e["samples_json"], e.get("data_dir")) for e in meta.get("extra", [])] != want
                     or any(e["samples_json_sha256"] != _sha256(sj) for e, (sj, _) in zip(meta.get("extra", []), extras)))
            prov.update({"trained_at": meta["trained_at"], "n_samples": meta["n_samples"], "samples_json_sha256": meta["samples_json_sha256"], "git_commit": meta["code"]["git_commit"], "power_range_kw": meta["power_range_kw"], "stale": stale})
            if stale and os.environ.get("DCT_ALLOW_STALE_MODEL") != "1":
                raise StaleModelError("model.pkl이 지금 학습 데이터(samples.json)와 맞지 않는다(학습 이력의 해시가 다르다). 다시 학습한다: "
                                      "cd experiments/surrogate_model && uv run --python 3.13 python train_predictor.py"
                                      + (" --cac --out model_cac.pkl" if cac else "") + "  (일부러 옛 모델을 쓰려면 DCT_ALLOW_STALE_MODEL=1)")
        pred.provenance = prov
        return pred

    specs = {s["id"]: s for s in json.loads(samples_json.read_text(encoding="utf-8"))["samples"]}
    data = [d for d in rm.load_dataset(data_dir, samples_json, False) if not d["holdout"]]
    for sj, dd in extras:
        specs.update({s["id"]: s for s in json.loads(sj.read_text(encoding="utf-8"))["samples"]})
        data += [d for d in rm.load_dataset(dd, sj, False) if not d["holdout"]]
    pred = pr.ResidualPredictor().fit(data, specs)
    pred.provenance = {"source": "fit_on_the_fly", "model_sha256": None, "samples_json_sha256": _sha256(samples_json), "n_samples": len(data), "stale": False,
                       "data_dir": data_dir.name, "containment": "cold" if cac else "hot"}
    return pred


def rack_title(name: str) -> str:
    """`rack_01` -> `Rack_01` (장면의 이름)."""
    return "Rack_" + name.split("_", 1)[1]


class L2Solver:
    def __init__(self, manifest: Manifest, cfg: Config, base=None, predictor=None, **kw):
        if base is None:
            from .solver_l1 import L1Solver

            base = L1Solver(manifest, cfg, **kw)
        self.base, self.m, self.cfg = base, manifest, cfg
        # 장면이 냉기 통로 격리(CAC)면 CAC 결과로 배운 보정 모델을 쓴다(L1이 장면에서 판단한 값, docs/34 6장)
        self.cac = bool(getattr(getattr(base, "lay", None), "cac", False))
        # 천장 회수 HAC 장면(칸막이 천장 위가 공통 회수 공간, docs/35)인지. 급기 부족 등급 규칙(LEAK_CAUTION_M3S)에 쓴다
        self.ceiling = bool(getattr(getattr(base, "lay", None), "ceiling", False)) and not self.cac
        self.predictor = predictor if predictor is not None else load_default_predictor(self.cac)
        self.estimates: dict[str, dict] = {}
        self._corr: dict[str, float] = {}   # 센서 키 -> 지연을 거친 보정량
        self.fallback_steps = 0
        self.last_reason = ""

    def set_supply(self, value: float) -> None:
        if hasattr(self.base, "set_supply"):
            self.base.set_supply(value)

    @property
    def provenance(self) -> dict | None:
        """이 모델의 출처(녹화의 시작 메시지에 실린다). 시험용 가짜 예측기는 None."""
        return getattr(self.predictor, "provenance", None)

    def controls_changed(self) -> None:
        if hasattr(self.base, "controls_changed"):
            self.base.controls_changed()

    def sample_of(self, controls: Controls) -> dict:
        """샘플 명세(예측기 입력): CRAC 팬 비율과 줄별 평균 전력."""
        n_rows = max(row for row, _ in self.m.racks.values())
        per_row: list[list[float]] = [[] for _ in range(n_rows)]
        for name, (row, _) in self.m.racks.items():
            per_row[row - 1].append(controls.power.get(name, self.cfg.power_ref))
        return {
            "fan": {f"CRAC_{c.split('_')[1]}": float(controls.fan.get(c, 1.0)) for c in self.m.cracs},
            "row_power_kw": [sum(v) / len(v) if v else self.cfg.power_ref for v in per_row],
            "rack_power_kw": {rack_title(n): float(controls.power.get(n, self.cfg.power_ref)) for n in self.m.rack_names},  # 범위 검사용(모델 입력은 아니다)
            "remove": [],
        }

    def uneven_rows(self, sample: dict) -> set[int]:
        """랙 하나가 줄 평균과 RACK_SPREAD_KW보다 크게 다른 줄 번호(1부터)."""
        out = set()
        for n, (row, _) in self.m.racks.items():
            if abs(sample["rack_power_kw"][rack_title(n)] - sample["row_power_kw"][row - 1]) > RACK_SPREAD_KW:
                out.add(row)
        return out

    def step(self, dt: float, controls: Controls) -> dict[str, float]:
        out = self.base.step(dt, controls)
        info = getattr(getattr(self.base, "sim", None), "flow_info", None) or getattr(self.base, "flow_info", None)
        # 보정 모델은 기준 급기 온도(t_supply_ref)에서 배웠다. 급기가 다르면 L1 값에서 그 차이만큼 빼서 넣고, 결과에 다시 더한다(식이 선형이라는 가정).
        shift = self.cfg.t_supply - self.cfg.t_supply_ref
        ours = {rack_title(n): out[f"{n}/temp_in"] - shift for n in self.m.rack_names if f"{n}/temp_in" in out}
        info = {"supply_m3s": float(info["supply_m3s"]), "aisle_leak_m3s": [float(x) for x in info["aisle_leak_m3s"]]}
        sample = self.sample_of(controls)
        r = self.predictor.predict(sample, ours, info)
        uneven = self.uneven_rows(sample)
        short_supply = self.ceiling and sum(info["aisle_leak_m3s"]) > LEAK_CAUTION_M3S
        self.last_reason = r.reason
        self.estimates = {}
        if r.fallback:
            self.fallback_steps += 1
        alpha = 1.0 - math.exp(-dt / self.cfg.tau_s)
        for n in self.m.rack_names:
            key = f"{n}/temp_in"
            t = rack_title(n)
            if key not in out or t not in r.corrected:
                continue
            base = ours[t] + shift
            target = float(r.corrected[t]) - ours[t]
            prev = self._corr.get(key)  # 처음에는 목표 보정량으로 시작한다(예열 구간을 따로 두지 않는다)
            cur = target if prev is None else prev + (target - prev) * alpha
            self._corr[key] = cur
            val = base + cur
            out[key] = val
            level = r.level[t]
            if abs(shift) > SUPPLY_VERIFIED_DELTA + 1e-9 and level == "ok":
                level = "caution"  # 선형 이동 가정을 확인한 범위 밖의 급기 온도(SUPPLY_VERIFIED_DELTA)
            if level == "ok" and self.m.racks[n][0] in uneven:
                level = "caution"  # 줄 안의 전력이 고르지 않다: 학습한 적 없는 조건(RACK_SPREAD_KW)
            if level == "ok" and short_supply:
                level = "caution"  # 급기 부족: 기준 계산은 천장으로 뜨거운 공기가 내려오는데 우리 계산은 내지 못한다(LEAK_CAUTION_M3S)
            self.estimates[key] = {"lower": round(val - (float(r.corrected[t]) - float(r.lower90[t])), 3),
                                   "upper": round(val + (float(r.upper90[t]) - float(r.corrected[t])), 3), "confidence": level}
        return out
