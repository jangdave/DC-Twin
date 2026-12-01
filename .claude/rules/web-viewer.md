---
paths:
  - "web/viewer/**"
---
# 웹 보기 화면

- 메뉴: 모니터링(서버 실시간) / 시뮬레이션(미리 계산한 값 12개, 서버에 붙으면 조건을 정해 정확하게) / 간이 계산(브라우저 L0, 팬·급기만 빠르게) / CCTV. 역할은 `docs/31`, 설계는 `docs/27`.
- 녹화는 HAC(`public/data/rec/`)와 CAC(`public/data/rec/cac/`) 각 10개.
- 화면 시험 캡처는 `shots/`(gitignore)에 쌓인다. 다 쓰면 지운다.
