"""끝난 OpenFOAM 사례(흐름장을 남긴 실행 폴더)가 기준 답으로 쓸 만한지 점검한다(V4 재발 방지, 2026-12-09).

긴 배치를 시작하기 전(사전 점검)과 배치 중 사례마다(run_batch.py --check) 돌린다.
WSL python3 + numpy만 쓴다. 사용:
    python3 check_case.py <실행 폴더> [--summary of_<id>_summary.json] [--ref 예전_of.csv] [--ours ours.csv] [--json 결과.json]

점검(실패하면 종료 코드 4):
1. 열 수지: 랙 열과 공조기 회수로 나간 열의 차이(extract.py 요약)가 MAX_BALANCE 안.
2. 랙 밖으로 새는 열: 랙 영역의 윗면·옆면으로 나가는 열(바람 + 난류 확산)과 앞면으로 거슬러 나가는 확산 열.
   랙 열은 뒷면으로만 나가야 한다. 다공질 랙만 쓰면 난류 확산으로 6 %쯤 샜다(V4). 합이 MAX_LEAK 안이어야 한다.
알림만(실패로 치지 않음): 랙 입구 온도의 줄 끝 - 가운데 차이, 예전 기준 답·우리 계산과의 RMSE.
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path

import numpy as np

MAX_BALANCE = 0.02  # 열 수지 차이 비율
MAX_LEAK = 0.01  # 랙 밖으로 새는 열 비율
RHOCP = 1.2  # kJ/(m3 K), extract.py와 같다


def read_internal(path, vector=False):
    s = path.read_text()
    m = re.search(r"internalField\s+nonuniform\s+List<(scalar|vector)>\s*(\d+)\s*\(", s)
    if m is None:
        raise ValueError(f"{path}: nonuniform internalField 없음")
    n = int(m.group(2))
    end = s.index("\n)", m.end())
    body = s[m.end():end]
    if vector:
        body = body.replace("(", " ").replace(")", " ")
    a = np.array(body.split(), dtype=float)
    return a.reshape(n, 3) if vector else a


def latest(run):
    ts = [d for d in run.iterdir() if d.is_dir() and re.fullmatch(r"\d+(\.\d+)?", d.name) and float(d.name) > 0]
    if not ts:
        raise SystemExit(f"{run}: 결과 시각 폴더가 없다(reconstructPar를 했는지 확인)")
    return max(ts, key=lambda d: float(d.name))


def read_csv(p):
    with open(p, encoding="utf-8") as f:
        return {r["rack_id"]: float(r["temp_c"]) for r in csv.DictReader(f)}


def rack_leak(run):
    hall = json.loads((run / "case_layout.json").read_text(encoding="utf-8"))
    meta = json.loads((run / "case_meta.json").read_text(encoding="utf-8"))
    vox = np.load(run / "case_voxels.npz")
    shape = tuple(int(v) for v in vox["shape"]); dx = float(vox["dx"])
    solid = np.unpackbits(vox["solid"])[: int(np.prod(shape))].astype(bool).reshape(shape, order="F")
    keep = (~solid).ravel(order="F")
    t = latest(run)
    nu = 1.5e-5; pr = 0.71
    tp = run / "constant" / "transportProperties"
    if tp.exists():
        s = tp.read_text()
        nu = float((re.search(r"\bnu\s+([0-9.eE+-]+);", s) or [0, nu])[1])
        pr = float((re.search(r"\bPr\s+([0-9.eE+-]+);", s) or [0, pr])[1])

    def grid(v):
        if v.shape[0] != keep.sum():
            raise SystemExit(f"칸 수 불일치: 필드 {v.shape[0]}, case_voxels 유체 {keep.sum()}(판 칸이 case_voxels에 빠졌는지 확인)")
        f = np.full(keep.size, np.nan); f[keep] = v
        return f.reshape(shape, order="F")

    T = grid(read_internal(t / "T") - 273.15)
    U = read_internal(t / "U", vector=True)
    Ug = np.stack([grid(U[:, c]) for c in range(3)], -1)
    at = grid(read_internal(t / "alphat")) if (t / "alphat").exists() else np.zeros(shape)
    alpha = at + nu / pr  # 난류 + 분자 열확산(m2/s, 부시네스크 풀이기는 운동학 단위)
    tsup = float(meta.get("t_supply_c") or 18.0)
    zoff = float(meta.get("z_off_cm") or 0.0)
    A = dx * dx

    def rng(lo, hi, n):
        i0 = int(np.floor(lo / 100.0 / dx + 1e-6)); i1 = max(i0 + 1, int(np.ceil(hi / 100.0 / dx - 1e-6)))
        return max(0, i0), min(n, i1)

    boxes = []
    in_rack = np.zeros(shape, dtype=bool)
    for r in hall["racks"]:
        (x0, y0, z0), (x1, y1, z1) = r["min"], r["max"]
        b = (*rng(x0, x1, shape[0]), *rng(y0, y1, shape[1]), *rng(z0 + zoff, z1 + zoff, shape[2]))
        boxes.append((r, b)); in_rack[b[0]:b[1], b[2]:b[3], b[4]:b[5]] = True

    def face(b, ax, side):
        """랙 상자 b의 ax축 side(-1 낮은 쪽, +1 높은 쪽) 면. 바깥으로 나가는 열(kW): 바람(공급 온도 기준, 상류 온도), 확산."""
        lo = [b[0], b[2], b[4]]; hi = [b[1], b[3], b[5]]
        sl_in = [slice(lo[i], hi[i]) for i in range(3)]; sl_out = list(sl_in)
        k_in = lo[ax] if side < 0 else hi[ax] - 1; k_out = k_in + side
        if k_out < 0 or k_out >= shape[ax]:
            return 0.0, 0.0
        sl_in[ax] = slice(k_in, k_in + 1); sl_out[ax] = slice(k_out, k_out + 1)
        ti, to = T[tuple(sl_in)], T[tuple(sl_out)]
        ok = ~(np.isnan(ti) | np.isnan(to) | in_rack[tuple(sl_out)])  # 고체·판 칸, 이웃 랙과 맞닿은 면은 뺀다
        un = side * 0.5 * (Ug[tuple(sl_in)][..., ax] + Ug[tuple(sl_out)][..., ax])  # + = 바깥으로
        tup = np.where(un > 0, ti, to)
        adv = float(np.sum(np.where(ok, un * (tup - tsup), 0.0))) * A * RHOCP
        al = 0.5 * (alpha[tuple(sl_in)] + alpha[tuple(sl_out)])
        dif = float(np.sum(np.where(ok, al * (ti - to) / dx, 0.0))) * A * RHOCP
        return adv, dif

    tot = {"top_adv": 0.0, "top_diff": 0.0, "side_adv": 0.0, "side_diff": 0.0, "front_diff": 0.0}
    per = {}
    for r, b in boxes:
        fax, fsg = r["front"]
        side_ax = 1 - fax
        a1, d1 = face(b, 2, +1)
        sa = sd = 0.0
        for sg in (-1, 1):
            a2, d2 = face(b, side_ax, sg); sa += a2; sd += d2
        _, df = face(b, fax, fsg)
        tot["top_adv"] += a1; tot["top_diff"] += d1; tot["side_adv"] += sa; tot["side_diff"] += sd; tot["front_diff"] += df
        per[r["name"]] = round(a1 + d1 + sa + sd + df, 2)
    return tot, per, t.name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--summary", type=Path, default=None, help="extract.py 요약(of_<id>_summary.json)")
    ap.add_argument("--ref", type=Path, default=None, help="비교할 예전 기준 답(of_<id>.csv)")
    ap.add_argument("--ours", type=Path, default=None, help="우리 계산(ours_<id>.csv)")
    ap.add_argument("--json", type=Path, default=None)
    a = ap.parse_args()
    meta = json.loads((a.run / "case_meta.json").read_text(encoding="utf-8"))
    power = float(meta.get("total_power_kw") or 0.0)
    out = {"run": str(a.run), "rack_plates": meta.get("rack_plates"), "ceil_cold_open": meta.get("ceil_cold_open"), "fail": []}
    if a.summary and a.summary.exists():
        s = json.loads(a.summary.read_text(encoding="utf-8"))
        eb = s.get("energy_balance_kW", {})
        hin, hout = eb.get("rack_heat_in"), eb.get("carried_out_by_crac_returns")
        if hin:
            out["balance_ratio"] = round(abs(hout - hin) / hin, 4)
            if out["balance_ratio"] > MAX_BALANCE:
                out["fail"].append(f"열 수지 차이 {out['balance_ratio']:.1%} > {MAX_BALANCE:.0%}")
        ai = s.get("rack_inlet_anchor_C", {})
        if "end_racks_mean" in ai:
            out["end_minus_middle_C"] = round(ai["end_racks_mean"] - ai["middle_racks_mean"], 2)
    tot, per, tname = rack_leak(a.run)
    leak = sum(tot.values())
    out.update(time=tname, leak_kW={k: round(v, 2) for k, v in tot.items()}, leak_total_kW=round(leak, 2),
               leak_ratio=round(leak / power, 4) if power else None,
               leak_top_racks=dict(sorted(per.items(), key=lambda kv: -kv[1])[:5]))
    if power and leak / power > MAX_LEAK:
        out["fail"].append(f"랙 밖으로 새는 열 {leak:.1f} kW({leak / power:.1%}) > {MAX_LEAK:.0%}")
    if a.ref and a.ref.exists() and a.summary:
        new = read_csv(a.summary.with_name(a.summary.name.replace("_summary.json", ".csv")))
        ref = read_csv(a.ref); k = sorted(set(new) & set(ref))
        out["rmse_vs_ref_C"] = round(float(np.sqrt(np.mean([(new[i] - ref[i]) ** 2 for i in k]))), 2)
    if a.ours and a.ours.exists() and a.summary:
        new = read_csv(a.summary.with_name(a.summary.name.replace("_summary.json", ".csv")))
        ours = read_csv(a.ours); k = sorted(set(new) & set(ours))
        out["rmse_vs_ours_C"] = round(float(np.sqrt(np.mean([(new[i] - ours[i]) ** 2 for i in k]))), 2)
    out["ok"] = not out["fail"]
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    print(txt)
    if a.json:
        a.json.write_text(txt, encoding="utf-8")
    sys.exit(0 if out["ok"] else 4)


if __name__ == "__main__":
    main()
