# 변경 이력

## v4.0.0 — 2026-12-05

- **`/tmp` 청소 (`tmpclean.py`)** — tmpfs(=RAM)의 오래된 내 파일 삭제. 심볼릭 링크 불추적, 열린 파일(fd·mmap·cwd) 제외,
  평상시 24h / 사용률 70% 이상이면 2h·큰 파일 우선(60% 미만에서 중단).
- **에이전트 세션 복구 (`recover.py`)** — 일반 터미널에서 돌던 에이전트(pi·claude·codex·gemini·opencode)를 장부로 추적하고,
  OOM·비정상 재부팅으로 사라진 세션만 새 터미널에서 이어받음. sweeper가 직접 종료한 세션·정상 종료는 복구하지 않음.
  재시도 2회 / 쿨다운 30분 / 1회 3개 상한. 5분 주기 `orphan-sweeper-recover.timer`.
- **스왑 회수 (`swapreclaim.py`, `bin/orphan-sweeper-swap`)** — 사용률·가용 RAM·PSI·쿨다운 조건에서 `swapoff -a && swapon -a`.
  root 소유 래퍼 + 단일 경로 sudoers(`./install.sh --with-swap`), 래퍼가 조건을 재검증하고 실패 시에도 `swapon`으로 복구.
- **sweeper 연동** — `--recover-only`, `--no-tmpclean/--no-recover/--no-swap`, `state/` 종료 원장, 새 config 섹션
  (섹션이 없으면 꺼짐).
- **유닛 변경** — 서비스에서 `NoNewPrivileges`(sudo 차단)·`PrivateTmp`(/tmp 격리) 제거, `ReadWritePaths`에 `state`·`/tmp` 추가.
- **수정**: 스왑 회수 실패(래퍼 미설치)는 쿨다운을 기록하지 않음.
- **README 전면 개편**, 테스트 +44항목(총 66).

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
