# 변경 이력

## v3 — 2026-12-01 (P2 보완)

- **무인 tmux 세션 모듈** — 부모(셸)가 살아있어 게이트 1로 잡히지 않던 방치 세션을 정리한다.
  `session_attached == 0` + `pane_activity` 경과 + 샘플 전체 CPU 0을 요구하고,
  `[tmux] patterns`에 있는 **에이전트·MCP만** 대상으로 한다. pane의 셸은 살리고 안의 트리만 종료한다.
- **`--stats`** — `history.jsonl`을 일별·분류별로 집계.
- **알림** — 종료·경고가 있을 때 `notify-send` (DISPLAY 없으면 생략).
- **스왑 압박 경고** — `swap_warn_pct`(기본 90%) 초과 시 로그·알림에 `swapoff -a` 힌트.
- **도입 안전장치 `report_until`** — 지정 날짜까지 kill 대신 보고만.
- **유닛 하드닝** — `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`, `ProtectControlGroups`,
  `RestrictNamespaces`, `MemoryMax=256M`, `ReadWritePaths=logs`.
- **테스트 확장** — 게이트 5·6·7 및 tmux 모듈 9항목 추가 (총 22항목).

## v2 — 2026-12-01 (코드 리뷰 P0/P1)

- 테스트가 실제 사용자 프로세스를 종료하던 문제 — 테스트 config의 `[targets]` 격리.
- 회수량이 스왑을 세지 않던 문제 — `VmSwap` 합산, `freed_rss_mb`/`freed_swap_mb` 분리.
- `[targets]` 누락으로 고아 `pytest`·브라우저 에이전트·python 워커를 못 잡던 문제.
- `install.sh`가 타이머 비활성 상태에서 중단되던 문제.
- PID 재사용 경합 — 종료 직전 `starttime` 재검증.
- 자손을 분류 없이 전부 종료하던 문제 — cgroup·tty·uid 재검사 후만 포함.
- 유휴 판정을 6초 1회 → 3회 샘플로 강화.
- 실행 주기 하루 1회 → 2시간마다. 로그 1MB 회전.

## v1 — 2026-12-01

- 최초 릴리스: 7개 안전 게이트, systemd 사용자 타이머, 13항목 테스트, MIT 라이선스.
