# DC-Twin (가상 데이터센터 디지털 트윈) — 포트폴리오 프로젝트

## 목적
Omniverse(OpenUSD 기반 저작·시뮬레이션)와 Unreal Engine 5.8(운영자용 클라이언트)을 역할 분리해 연결한 **공개 가능한 소형 디지털 트윈**을 만든다. 목표 직군은 UE 클라이언트 개발자이며, 시뮬레이션/데이터 직군으로의 확장 가능성을 함께 보여준다.
문서 목록은 `docs/README.md`(설계 `docs/01`, 일정 `docs/02`, 실험 `docs/03`).

## 절대 규칙 (회사 자산 분리)
- 이 저장소는 **공개 포트폴리오용**이다. 재직 회사 프로젝트(`D:\UnrealProject\` 아래 업무 프로젝트)의 **코드·에셋·데이터·고객사/내부 명칭을 복사하거나 붙이지 않는다.** 금지어 목록은 로컬 파일 `.claude/cleanroom-terms.local.txt`(gitignore)에만 둔다.
- 해당 프로젝트는 **읽기 전용 참조**다. 설계 아이디어(계층 구조, 서비스 분리, 배포 절차)만 참고하고 **코드는 새로 작성**한다.
- 모델링은 직접 제작(Blender)한 **가상 시설**만 쓴다. 실제 시설 형상/도면/좌표/로고 금지.
- 시뮬레이션 결과는 "시각화 목적"으로 표기하고 공학적 정확성을 주장하지 않는다(`docs/04_clean_room_policy.md`).
- 회사 자산을 참조하는 시험 스크립트는 gitignore된 `experiments/omniverse_probe/local_only/`(및 `out/local_only/`)에만 둔다. 시험용 Unreal 프로젝트는 저장소 밖 `D:\ue_probe\`에 둔다.
- **외부 CFD 도구(Reality DC 등 상용 포함)의 결과·모델 파일(`*.vtk`, `*.vtu`, `*.vti`, `*.room`)과 화면은 저장소, PR, 영상, 문서에 올리지 않는다.** 변환 결과는 gitignore된 `sim/out/local_only/`에만 쓴다. **Reality DC 사용은 라이선스 확인 전까지 보류**(2026-11-04, 사용자 결정). CI(`external_guard.test.js`)가 추적 파일을 검사한다.
- 커밋 전에 `git diff --cached`에서 금지어와 업무 머티리얼·파라미터 이름이 0건인지 확인한다(`clean-room-check` 스킬).
- 서버 접근 토큰, `.env` 값은 커밋하지 않고 대화나 로그에 찍지 않는다. 서버를 `127.0.0.1` 밖으로 열면 토큰이 필수다(`server/README.md`).
- `D:\UnrealProject\**`, `D:\omniverse-labs-main\**`는 수정하지 않는다(권한으로도 차단).

## 구조 요약
```
hall01.config.json → build_scene.py → 장면 USD(prim 경로 + dct: 메타데이터)
   → 열 계산: Warp(hall60_sim, L1) + 보정 모델(L2), 기준 답: OpenFOAM(WSL)
   → 서버(sim/sensors, Omniverse Kit 안에서 실행 가능) → WebSocket → 웹 보기 화면(web/viewer)
   → (나중) UE 5.8 클라이언트: USD 임포트 + WebSocket 수신
```
데이터 경로 3종: ① 정적 USD ② 미리 계산한 데이터(녹화, 흐름장) ③ 서버 실시간 값.

| 경로 | 내용 |
|---|---|
| `docs/` | 기획·설계·로드맵·실험·정책, `docs/decisions/`(ADR) |
| `blender/`, `usd/` | .blend 원본과 내보내기 스크립트, 내보낸 USD(`assets/`, `scenes/`) |
| `usd/scenes/hall01.config.json` | 홀 배치 원본(HAC + 천장 회수, `docs/35`). CAC는 `hall01_cac.config.json`(`docs/34`). 장면은 이 파일들에서만 만든다 |
| `scripts/usd_tools/` | `build_scene.py`(장면 생성), `validate_usd.py`, `finalize_asset.py` |
| `sim/thermal/` | 열 계산(Warp `hall60_sim.py`)과 보정 모델(`predictor.py`, `residual_model.py`), 시험, uv 환경 |
| `sim/openfoam/` | OpenFOAM 사례 만들기·실행·결과 꺼내기 |
| `sim/sensors/`, `server/` | 센서 시나리오 생성기와 서버 코드(`serve.py`, `api.py`), 실행 구성(`run_local.ps1`, `-Kit`은 Kit 안 로컬 서버). `server/README.md` |
| `sim/library.json` | 미리 계산해 두는 상태와 시나리오 정의(`scripts/make_sim_library.py`) |
| `web/viewer/` | 웹 보기 화면(Three.js, Vite, GitHub Pages). `web/viewer/README.md`, 메뉴 역할은 `docs/31` |
| `experiments/` | 비교 실험과 결과(`results/`), OpenFOAM 사례(`openfoam_baseline/`), 보정 모델 학습(`surrogate_model/`), 실험 환경(`omniverse_probe/`) |
| `gateway/` | MQTT 게이트웨이 예제. 손대지 않는다(운영 경로는 `server/`) |
| `unreal/` | UE 5.8 프로젝트 `unreal/DataCenter_DT/` (후순위) |

## 컨벤션
- **USD**: prim 경로 `/DC/Hall{NN}/Row{NN}/Rack_{NN}/...`, 단위 cm, Up-axis Z, 커스텀 속성 접두 `dct:`. 상세는 `usd-conventions` 스킬.
- **홀 장면**: 손으로 고치지 않는다. config를 고치고 `build_scene.py` → `validate_usd.py`. 시뮬레이션 입력은 장면 USD에서 읽는다(하드코딩 금지, 나중에 랙 이동 후 재시뮬레이션).
- **Python**: `uv`, 3.13(`ovrtx` 휠 호환). 시스템 Python 3.14는 쓰지 않는다.
- **Git**(`docs/06_workflow.md`): `main`에서 직접 작업하지 않는다. `feat|fix|docs|chore|exp/<주제>` 브랜치 → Conventional Commits(`type(scope)`는 영어, **제목·본문은 한글**) → PR → Squash merge. 바이너리는 Git LFS. 커밋·푸시·PR·병합은 위임받았다(2026-11-02): CI 통과 뒤 병합. force push, `main` 직접 push 금지.
- 폴더별 규칙(MQTT 토픽, UE C++ 명명 등)은 `.claude/rules/`에 있고 해당 폴더 파일을 열 때 읽힌다.

## 문서·용어 규칙
- 인수인계할 수 있게 **쉬운 말**로 쓰고, 용어는 `docs/07_glossary_and_writing_rules.md`의 "쓰는 말"로 통일한다. 약어는 처음에 풀어 쓰고, 새 용어는 용어집에 추가한다.
- 문서 맨 위에 목적과 상태(초안/채택/폐기)를, 결정에는 이유와 다른 방법을 적는다.
- "하네스", "클린룸", "스모크 테스트", "베이크" 대신 "작업 환경 설정", "회사 자산 분리 규칙", "동작 확인 테스트", "미리 계산한 데이터"를 쓴다.

## 검증
PR 전에 바꾼 곳에 해당하는 시험을 돌린다. 명령, 시간, 순서는 `verify-all` 스킬. 실패하면 이유를 밝히고 고친다(시험을 약하게 바꾸지 않는다).
- 웹은 `npx vitest run`(`web/viewer`), 파이썬은 `uv run --python 3.13 ... python -m pytest tests`(폴더마다).
- 120초 도구 제한을 넘는 것(화면 시험, Warp 시험 약 6분, OpenFOAM)은 백그라운드로 돌린다.
- 띄운 서버, 브라우저, Kit(`kit.exe`) 프로세스는 끝낸다. OpenFOAM은 한 번에 하나만, 여러 사례는 `keepalive.py`로.

## 작업 방식
- **지금 하는 일**: 시뮬레이션 정확도 검증(`docs/32`). V1~V3는 끝났다(V3: 기준 답 격자 불확실성 약 0.2도, 5 cm 대비). V4(모델 개선) 중: OpenFOAM 기준 계산을 랙 판 + 천장 틈 판 + 랙 앞쪽 0.3 m 열 없음으로 바꿔, 사전 점검(`surrogate/preflight.sh`, 통과) 뒤 HAC·CAC 각 103개를 반복 2,000회로 다시 계산하는 중(12-09 20:13 시작, 약 80시간)(`results/surrogate_v4hac`, `surrogate_v4cac`, `experiments/results/V4_rack_enclosure.md` 9장). 긴 배치 전에는 최종 설정으로 사전 점검을 먼저 한다. 끝나면 보정 모델 재학습·재평가·화면 데이터 교체. 남은 후보와 판단 근거는 `experiments/results/V2_unseen_conditions.md` 3절과 `docs/32`.
- **우선순위**: 시뮬레이션과 센서 데이터의 연동·표현이 가장 중요하다(`docs/14`). 순서는 ① 내부 구조 → ② 시뮬레이션 → ③ 화면. **2026-11-16부터 Unreal은 후순위**(웹 먼저). Unreal 작업은 사용자가 다시 말할 때 시작한다.
- 설계 결정은 `docs/decisions/ADR-XXX-*.md`에 한 장씩(결정, 근거, 대안, 한계). 외부 도구 지원 상태는 **공식 문서로 확인한 날짜와 버전**을 적는다.

## 환경
RTX 5090 32GB / Ryzen 9 9950X3D / RAM 126GB / UE 5.8.3 / Blender 5.1 / Node, Git, uv, WSL. 상세와 확인 날짜는 `docs/05_env_status.md`(점검 `scripts/check_env.ps1`).
- Docker Engine은 WSL Ubuntu 24.04에 있다(Desktop은 라이선스 때문에 안 씀). WSL 명령은 PowerShell과 인용이 엉키므로 스크립트 파일로 만들어 `wsl -e bash <파일>`로 돌린다.
- Omniverse Kit SDK 110.4.0(`D:\omniverse-kit\kit-app-template`, 앱 `dctwin.base_editor`), Warp 1.18.0.
- 도구 경로: Blender `C:\Program Files\Blender Foundation\Blender 5.1\blender.exe`, GitHub CLI `C:\Users\User\tools\gh-2.102.0\bin\bin\gh.exe`(PATH 미등록).
