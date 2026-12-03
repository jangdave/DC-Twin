"""V3 격자 의존성(docs/32): 같은 조건을 두 격자로 푼 OpenFOAM 결과(of_<id>*.csv)를 랙별로 비교해 표(마크다운)로 낸다.

사용 (저장소 루트에서, 시스템 파이썬도 됨. numpy만 씀):
    python experiments/openfoam_baseline/compare_grid.py --base results/surrogate_unseen --new results/v3_dx075 --ids u01_normal u04_same_aisle_two_off

- 센서 칸 값(of_<id>.csv)과 랙 앞 한 겹 평균(of_<id>_front_mean.csv) 둘 다 본다. 센서 칸 값은 칸 크기에 따라 칸이 덮는 부피가 달라지므로,
  앞 한 겹 평균이 격자에 덜 민감한 값이다.
- 차이는 "새 격자 - 기준 격자"(도). 줄 끝 랙은 Rack 번호 끝자리가 1 또는 0(각 줄의 첫째, 열째)이다.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent


def load(path: Path) -> dict[str, float]:
    with path.open(encoding="utf-8") as f:
        return {r["rack_id"]: float(r["temp_c"]) for r in csv.DictReader(f)}


def is_end(rack: str) -> bool:
    n = int(rack.split("_")[1])
    return n % 10 in (0, 1)


def stats(a: dict[str, float], b: dict[str, float]) -> dict:
    ids = sorted(a)
    if set(ids) != set(b):
        raise SystemExit(f"랙 목록이 다르다: {sorted(set(a) ^ set(b))}")
    x = np.array([a[i] for i in ids]); y = np.array([b[i] for i in ids]); d = y - x
    end = np.array([is_end(i) for i in ids])
    k = int(np.argmax(np.abs(d)))
    top = lambda v: [ids[j].split("_")[1] for j in np.argsort(-v)[:5]]  # noqa: E731
    return {
        "rmse": float(np.sqrt(np.mean(d ** 2))), "bias": float(d.mean()), "max_abs": float(abs(d[k])), "max_rack": ids[k], "max_signed": float(d[k]),
        "corr": float(np.corrcoef(x, y)[0, 1]),
        "mean": (float(x.mean()), float(y.mean())), "max": (float(x.max()), float(y.max())),
        "end_minus_mid": (float(x[end].mean() - x[~end].mean()), float(y[end].mean() - y[~end].mean())),
        "top5": (top(x), top(y)),
        "n_over_0_5": int((np.abs(d) > 0.5).sum()), "n_over_1": int((np.abs(d) > 1.0).sum()),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=Path, required=True, help="기준 격자 결과 폴더(of_<id>.csv)")
    ap.add_argument("--new", type=Path, required=True, help="새 격자 결과 폴더")
    ap.add_argument("--ids", nargs="+", required=True)
    ap.add_argument("--labels", nargs=2, default=["10 cm", "7.5 cm"])
    ap.add_argument("--out", type=Path, default=None, help="마크다운 저장 경로(없으면 화면에만)")
    ap.add_argument("--json", type=Path, default=None, help="숫자를 JSON으로도 저장")
    a = ap.parse_args()
    lb, ln = a.labels
    lines, out = [], {}
    for sid in a.ids:
        prog = {}
        for tag, d in (("base", a.base), ("new", a.new)):
            p = json.loads((d / "progress.json").read_text(encoding="utf-8")).get(sid, {})
            prog[tag] = p
        out[sid] = {"progress": prog}
        lines.append(f"### {sid}\n")
        lines.append(f"- 계산 상태: {lb} {prog['base'].get('status')}({prog['base'].get('iterations')}회), "
                     f"{ln} {prog['new'].get('status')}({prog['new'].get('iterations')}회, 계산 {prog['new'].get('solve_wall_s', 0) / 60:.0f}분)\n")
        lines.append(f"| 값 | RMSE | 편향 | 최대 차이(랙) | 상관 | 평균 {lb} → {ln} | 최대 {lb} → {ln} | 줄 끝-가운데 {lb} → {ln} | 0.5도 넘는 랙 | 1도 넘는 랙 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")
        for kind, suffix in (("센서 칸", ""), ("앞 한 겹 평균", "_front_mean")):
            s = stats(load(a.base / f"of_{sid}{suffix}.csv"), load(a.new / f"of_{sid}{suffix}.csv"))
            out[sid][kind] = s
            lines.append(f"| {kind} | {s['rmse']:.2f} | {s['bias']:+.2f} | {s['max_signed']:+.2f} ({s['max_rack']}) | {s['corr']:.2f} | "
                         f"{s['mean'][0]:.2f} → {s['mean'][1]:.2f} | {s['max'][0]:.2f} → {s['max'][1]:.2f} | "
                         f"{s['end_minus_mid'][0]:+.2f} → {s['end_minus_mid'][1]:+.2f} | {s['n_over_0_5']} | {s['n_over_1']} |")
        s = out[sid]["센서 칸"]
        lines.append(f"\n가장 뜨거운 랙 5기(센서 칸): {lb} {', '.join(s['top5'][0])} / {ln} {', '.join(s['top5'][1])}\n")
    text = "\n".join(lines)
    print(text)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
    if a.json:
        a.json.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
