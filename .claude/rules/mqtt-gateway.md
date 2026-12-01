---
paths:
  - "gateway/**"
  - "sim/sensors/**"
---
# MQTT와 게이트웨이

- 토픽: `dct/v1/{hall}/{asset}/{metric}`(예: `dct/v1/hall01/rack_01/temp_in`). 페이로드는 JSON(`ts`, `value`, `unit`, `quality`).
- 시나리오 이름은 MQTT에 없고 게이트웨이 재생 입력에서만 온다(`docs/11`).
- `gateway/`는 처음 설계의 예제 경로로만 남긴다. 운영 경로는 `server/`(`docs/30` 6절).
