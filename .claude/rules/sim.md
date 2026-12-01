---
paths:
  - "sim/**"
  - "experiments/**"
  - "server/**"
---
# 시뮬레이션과 실험

- 열 계산과 보정 모델은 `sim/thermal/dct_thermal/`(2026-11-13 `experiments/`에서 옮김, 옛 위치는 연결 파일만, `docs/30` M12). OpenFOAM 도구는 `sim/openfoam/`(2026-11-15 이동, 옛 위치는 연결 파일).
- 외부 솔버(FDS, OpenFOAM) 결과는 같은 격자 `.npy` 형식으로 받는다(방향은 `docs/17` 머리말. ADR은 아직 없음).
- `experiments/surrogate_model/model*.pkl`은 저장소에 올리지 않는다.
- Kit 서버(`run_local.ps1 -Kit`)의 정확한 계산은 팬 상태별 OpenFOAM 흐름 + Warp 온도 계산(`docs/31`). Kit 스크립트는 파일이 있는 상태에서 실행한다(없으면 종료되지 않는다). 배포는 나중.
- OpenFOAM은 사례당 HAC 약 37분, CAC 약 29분(칸 10 cm, 16코어). 끝나면 WSL `~/foam_runs/`를 정리한다(`job_*` 초기값 폴더는 남긴다).
