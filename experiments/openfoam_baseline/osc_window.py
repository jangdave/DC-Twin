"""반복 한도 값을 그대로 써도 되는지(흔들림 확인, docs/33 7.1과 같은 지표): osc_probe.sh가 250회마다 뽑은 랙 입구 온도를 요약한다.

사용 (저장소 루트에서, 시스템 파이썬도 됨. numpy만 씀):
    python experiments/openfoam_baseline/osc_window.py --osc results/v3_dx075_osc --main results/v3_dx075 \
        --base results/surrogate_unseen --ids u01_normal u04_same_aisle_two_off

- 구간: 3,000~4,500회의 7개 시점. 랙마다 흔들림 폭(최대-최소), 3,500회 값과 구간 평균의 차이, 3,000 → 4,500회 평균 변화를 본다.
- --main을 주면 본 계산(of_<id>.csv, 3,500회)과 흔들림 확인의 3,500회 값 차이(다시 계산해도 같은 값인지)를 본다.
- --base를 주면 기준 격자(3,500회)와 새 격자 구간 평균의 차이를 함께 내어, 격자 차이가 흔들림보다 큰지 본다.
- 센서 칸 값(<시점>.csv)과 앞 한 겹 평균(<시점>_front_mean.csv) 둘 다 본다. 온도 단위는 도(°C).
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
WINDOW = list(range(3000, 4501, 250))


def load(path: Path) -> dict[str, float]:
    with path.open(encoding="utf-8") as f:
        return {r["rack_id"]: float(r["temp_c"]) for r in csv.DictReader(f)}


def arr(d: dict[str, float], ids: list[str]) -> np.ndarray:
    return np.array([d[i] for i in ids])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--osc", required=True, help="osc_probe.sh 결과 폴더(results/ 아래 이름 또는 경로)")
    ap.add_argument("--main", default=None, help="본 계산 결과 폴더(of_<id>.csv)")
    ap.add_argument("--base", default=None, help="비교할 기준 격자 결과 폴더(of_<id>.csv)")
    ap.add_argument("--ids", nargs="+", required=True)
    a = ap.parse_args()
    res = lambda p: (HERE / "results" / p) if not Path(p).is_absolute() and not Path(p).exists() else Path(p)  # noqa: E731
    for sid in a.ids:
        od = res(a.osc) / sid
        print(f"### {sid}\n")
        print("| 값 | 흔들림 폭 최대 / 가운데 | 3,500회 값 − 구간 평균 최대 | 3,000 → 4,500회 평균 변화 | 2,000 → 3,500회 평균 변화 |"
              + (" 본 계산과 3,500회 차이 최대 |" if a.main else "")
              + (" 기준 격자와 차이(구간 평균) 편향 / 최대 |" if a.base else ""))
        print("|---|---|---|---|---|" + ("---|" if a.main else "") + ("---|" if a.base else ""))
        for kind, suf in (("센서 칸", ""), ("앞 한 겹 평균", "_front_mean")):
            ts = {t: load(od / f"t{t}{suf}.csv") for t in WINDOW + [2000]}
            ids = sorted(ts[3500])
            w = np.stack([arr(ts[t], ids) for t in WINDOW])
            span = w.max(0) - w.min(0)
            mean = w.mean(0)
            d35 = np.abs(arr(ts[3500], ids) - mean)
            k = int(np.argmax(span))
            row = (f"| {kind} | {span.max():.2f} ({ids[k]}) / {np.median(span):.2f} | {d35.max():.2f} | "
                   f"{(w[-1] - w[0]).mean():+.3f} | {(arr(ts[3500], ids) - arr(ts[2000], ids)).mean():+.3f} |")
            if a.main:
                m = load(res(a.main) / f"of_{sid}{suf}.csv")
                row += f" {np.abs(arr(m, ids) - arr(ts[3500], ids)).max():.2f} |"
            if a.base:
                b = load(res(a.base) / f"of_{sid}{suf}.csv")
                g = mean - arr(b, ids)
                j = int(np.argmax(np.abs(g)))
                row += f" {g.mean():+.2f} / {g[j]:+.2f} ({ids[j]}) |"
            print(row)
        sm = [json.loads((od / f"t{t}_summary.json").read_text(encoding="utf-8")) for t in WINDOW]
        eb = [s["energy_balance_kW"]["carried_out_by_crac_returns"] / s["energy_balance_kW"]["rack_heat_in"] * 100 for s in sm]
        sp = [s["rack_through_speed_ms"]["mean"] for s in sm]
        print(f"\n- 구간 열 수지(회수/발열): {min(eb):.1f} ~ {max(eb):.1f} %, 랙 통과 풍속 평균 {min(sp):.3f} ~ {max(sp):.3f} m/s")
        rr = np.genfromtxt(od / "residuals.csv", delimiter=",", names=True)
        last = rr[rr["iter"] >= 3000]
        print(f"- 3,000회 뒤 시작 잔차 가운데 값: Ux {np.median(last['Ux']):.1e}, T {np.median(last['T']):.1e}, p_rgh {np.median(last['p_rgh']):.1e}\n")


if __name__ == "__main__":
    main()
