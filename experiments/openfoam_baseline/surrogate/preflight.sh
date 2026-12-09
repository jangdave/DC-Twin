#!/bin/bash
# 사전 점검(V4 재발 방지, 2026-12-09): 긴 배치를 시작하기 전에 최종 설정 그대로 대표 사례를 돌리고 흐름장을 남겨
# sim/openfoam/check_case.py로 기준 답 자체를 점검한다(열 수지, 랙 밖으로 새는 열, 예전 기준 답·우리 계산과의 차이).
# 사용: wsl -e bash /mnt/d/Test/experiments/openfoam_baseline/surrogate/preflight.sh <사례 폴더 이름> <결과 폴더 이름> <id> [<id> ...]
#   예: preflight.sh cases_v4fix preflight_v4fix s01_normal s19_same_aisle_two_off
# 비교 대상(있으면): 결과 폴더의 ours_<id>.csv, 환경변수 REF(예전 기준 답 결과 폴더 이름)의 of_<id>.csv
# 출발 해: 환경변수 INIT(WSL 경로, 기본 ~/foam_runs/job_ceil_init). 비우면 처음 값에서 출발한다. 코어 NP(기본 16)
# 흐름장은 ~/foam_runs/pre_<사례 폴더>_<id>에 남는다(다음 점검이나 run_batch --init에 쓸 수 있다. 다 쓰면 지운다).
# EVERY(반복 수)를 주면 그 간격으로 저장하고 시각마다 센서 칸 온도를 꺼내, 마지막 값과의 최대 차이를 hist_<id>.csv에 남긴다
#   (반복 한도를 줄여도 되는지 판단, 2026-12-09).
# 종료 코드: 모든 사례가 통과하면 0, 하나라도 실패하면 4.
export WM_PROJECT_DIR=/usr/share/openfoam
CASES=$1; RESNAME=$2; shift 2
NP=${NP:-16}
INIT=${INIT-$HOME/foam_runs/job_ceil_init}
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CHECK=$ROOT/../../sim/openfoam/check_case.py
GUARD=$ROOT/../../sim/openfoam/solve_guard.py
RES=$ROOT/results/$RESNAME
mkdir -p "$RES"
N="nice -n 5"
rc_all=0
for ID in "$@"; do
  RUN=$HOME/foam_runs/pre_${CASES}_$ID
  echo "== $ID $(date '+%F %T')"
  rm -rf "$RUN"; mkdir -p "$RUN"; cp -r "$ROOT/surrogate/$CASES/$ID"/* "$RUN"/; cd "$RUN" || exit 1
  sed -i "s/numberOfSubdomains .*/numberOfSubdomains $NP;/" system/decomposeParDict
  [ -n "$EVERY" ] && sed -i "s/^writeInterval .*/writeInterval $EVERY;/; s/^purgeWrite .*/purgeWrite 0;/" system/controlDict
  find . -type f ! -name '*.npz' -exec sed -i 's/\r$//' {} +
  $N blockMesh > log.blockMesh 2>&1
  $N topoSet -dict system/topoSetDict.solid > log.topoSet.solid 2>&1
  $N subsetMesh fluid -patch solidWalls -overwrite > log.subsetMesh 2>&1
  python3 - <<'EOF'
import re
p = "constant/polyMesh/boundary"
s = open(p).read()
s = re.sub(r"(solidWalls\s*\{\s*type\s+)\w+;(\s*inGroups\s+)[^;]*;", r"\1wall;\2List<word> 1(wall);", s)
open(p, "w").write(s)
EOF
  $N topoSet -dict system/topoSetDict.zones > log.topoSet.zones 2>&1
  $N createPatch -overwrite > log.createPatch 2>&1
  rm -rf 0; cp -r 0.orig 0
  if [ -n "$INIT" ]; then  # run_batch.py --init과 같다: 내부 값만 옮기고 경계는 이 사례 것
    printf 'FoamFile { version 2.0; format ascii; class dictionary; object mapFieldsDict; }\npatchMap ();\ncuttingPatches ();\n' > system/mapFieldsDict
    $N mapFields "$INIT" -sourceTime latestTime > log.mapFields 2>&1 || { echo "mapFields 실패, 처음 값에서 출발"; rm -rf 0; cp -r 0.orig 0; }
  fi
  $N decomposePar -force > log.decomposePar 2>&1
  # 원천항이 칸을 못 잡으면(영역 겹침 등) 첫 반복에서 바로 멈춘다(sim/openfoam/solve_guard.py, 2026-12-09)
  python3 "$GUARD" --log log.solver -- $N mpirun --allow-run-as-root --oversubscribe -np $NP buoyantBoussinesqSimpleFoam -parallel
  if [ $? -eq 5 ]; then echo "원천항 점검 실패, 이 사례를 건너뛴다"; rc_all=4; continue; fi
  if [ -n "$EVERY" ]; then $N reconstructPar > log.reconstructPar 2>&1; else $N reconstructPar -latestTime > log.reconstructPar 2>&1; fi
  rm -rf processor*
  python3 "$ROOT/extract.py" "$RUN" "$RES/of_$ID" > extract.out 2>&1 || { echo "extract 실패"; tail -5 extract.out; rc_all=4; continue; }
  if [ -n "$EVERY" ]; then
    mkdir -p "$RES/hist"
    for T in $(ls -d [0-9]* | grep -vx 0 | sort -n); do
      EXTRACT_TIME=$T python3 "$ROOT/extract.py" "$RUN" "$RES/hist/of_${ID}_t$T" > /dev/null 2>&1
    done
    python3 - "$RES" "$ID" <<'EOF'
import csv, glob, re, sys
res, sid = sys.argv[1], sys.argv[2]
rd = lambda p: {r["rack_id"]: float(r["temp_c"]) for r in csv.DictReader(open(p))}
fs = sorted((int(re.search(r"_t(\d+)\.csv$", f).group(1)), f) for f in glob.glob(f"{res}/hist/of_{sid}_t*.csv") if "front_mean" not in f)
last = rd(fs[-1][1])
rows = ["iter,max_abs_diff_to_last_C,mean_C"]
for it, f in fs:
    v = rd(f); rows.append(f"{it},{max(abs(v[k] - last[k]) for k in last):.3f},{sum(v.values()) / len(v):.3f}")
open(f"{res}/hist_{sid}.csv", "w").write(chr(10).join(rows) + chr(10))
print(chr(10).join(rows))
EOF
  fi
  ARGS="--summary $RES/of_${ID}_summary.json --json $RES/check_$ID.json"
  [ -f "$RES/ours_$ID.csv" ] && ARGS="$ARGS --ours $RES/ours_$ID.csv"
  [ -n "$REF" ] && [ -f "$ROOT/results/$REF/of_$ID.csv" ] && ARGS="$ARGS --ref $ROOT/results/$REF/of_$ID.csv"
  python3 "$CHECK" "$RUN" $ARGS || rc_all=4
done
echo "preflight done rc=$rc_all $(date '+%F %T')"
exit $rc_all
