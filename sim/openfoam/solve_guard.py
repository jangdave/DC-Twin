#!/usr/bin/env python3
"""OpenFOAM 해 풀이를 띄우고, 첫 반복이 시작되면 원천항(fvOptions)이 칸을 제대로 잡았는지 확인한다.

사용: python3 solve_guard.py --log <run>/log.solver [--fvoptions <run>/constant/fvOptions] -- <해 풀이 명령 ...>
- 명령의 출력은 --log 파일에 쓴다(sh의 > log.solver와 같다).
- 첫 "Time = " 줄이 나오면 로그의 "- selected N cell(s)" 줄을 본다.
  하나라도 0칸이거나, 그 줄 수가 fvOptions의 selectionMode 수보다 적으면 해 풀이(프로세스 묶음 전체)를 끝내고 종료 코드 5.
  그 밖에는 해 풀이의 종료 코드를 그대로 돌려준다.
왜(2026-12-09): 랙 열 영역이 다른 영역과 겹쳐 비는 바람에 열이 0으로 들어간 계산을 91분 돌리고서야 알았다.
  OpenFOAM은 한 칸이 영역 하나에만 속하므로 겹친 영역은 조용히 빈다. 시작 몇 초 만에 알 수 있는 일이라 여기서 막는다.
"""
import argparse
import os
import re
import signal
import subprocess
import sys
import time

SEL = re.compile(r"selecting cells using cellZone (\S+)\s*\n\s*- selected (\d+) cell", re.M)


def problems(log_text, expected):
    """로그에서 원천항 칸 수 문제를 찾아 글 목록으로 돌려준다(없으면 빈 목록)."""
    found = SEL.findall(log_text)
    out = [f"원천항 영역 {z}: 0칸" for z, n in found if int(n) == 0]
    if expected and len(found) < expected:
        out.append(f"칸을 잡은 원천항 {len(found)}개 < fvOptions의 원천항 {expected}개")
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--log", required=True)
    p.add_argument("--fvoptions", default=None, help="기본: 로그 폴더의 constant/fvOptions")
    p.add_argument("--poll", type=float, default=2.0)
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        p.error("해 풀이 명령이 없다")
    fvo = a.fvoptions or os.path.join(os.path.dirname(os.path.abspath(a.log)), "constant", "fvOptions")
    expected = len(re.findall(r"\bselectionMode\b", open(fvo).read())) if os.path.exists(fvo) else 0
    with open(a.log, "w") as f:
        pr = subprocess.Popen(" ".join(cmd), shell=True, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
    checked = False
    while True:
        done = pr.poll() is not None
        if not checked:
            text = open(a.log, errors="ignore").read()
            started = re.search(r"^Time = ", text, re.M)
            if done or started:
                checked = True
                bad = problems(text, expected) if started else []  # 반복 전에 죽었으면 해 풀이 종료 코드를 그대로 준다
                if bad:
                    if not done:
                        os.killpg(pr.pid, signal.SIGTERM)
                        try:
                            pr.wait(30)
                        except subprocess.TimeoutExpired:
                            os.killpg(pr.pid, signal.SIGKILL)
                            pr.wait()
                    print("solve_guard: 원천항 점검 실패 - " + "; ".join(bad[:10]), flush=True)
                    with open(a.log, "a") as f:
                        f.write("\nsolve_guard: 원천항 점검 실패 - " + "; ".join(bad) + "\n")
                    sys.exit(5)
        if done:
            sys.exit(pr.returncode)
        time.sleep(a.poll)


if __name__ == "__main__":
    main()
