# orphan-sweeper v4 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox syntax.

**Goal:** /tmp 청소, 비정상 종료 에이전트 복구, 스왑 회수를 추가하고 README를 개편한다.
**Architecture:** 평면 모듈 3개(`tmpclean.py`, `recover.py`, `swapreclaim.py`)를 `sweeper.py`가 호출. 테스트는 표준 라이브러리 스크립트(기존 스타일).
**Tech Stack:** Python 3.11 stdlib, bash, systemd user units.
**Spec:** docs/superpowers/specs/2026-12-05-tmpclean-recover-swap-design.md

## Global Constraints
- 외부 의존성 없음, root 없이 동작(스왑 래퍼만 sudo).
- 테스트는 실제 사용자 프로세스·실제 /tmp를 건드리지 않는다(임시 디렉터리·합성 데이터).
- 모든 신규 모듈은 enable 스위치와 dry-run 지원.

## Review Focus
- 심볼릭 링크가 /tmp 밖을 가리켜도 밖을 지우지 않는다 → test_tmpclean
- 열려 있는 파일은 오래돼도 지우지 않는다 → test_tmpclean
- sweeper가 죽인 에이전트는 복구하지 않는다 → test_recover
- 복구 무한 루프 없음(재시도·쿨다운) → test_recover
- 래퍼는 조건 미충족 시 swapoff를 호출하지 않고, swapoff 실패 시 swapon을 호출한다 → test_swap

### Task 1: tmpclean — tests/test_tmpclean.py, tmpclean.py
- [ ] 실패 테스트 작성(오래된 파일 삭제 / 새 파일 보존 / symlink 불추적 / 열린 파일 보존 / 보호 이름 / 압박 모드 큰 파일 우선 / dry-run)
- [ ] 구현 `clean(cfg, root=Path("/tmp"), now=None, dry_run=False) -> dict`
- [ ] 통과 확인, 커밋

### Task 2: recover — tests/test_recover.py, recover.py
- [ ] 실패 테스트(장부 갱신 / 사라짐 분류: OOM·kills 원장·정상종료·재부팅 / 중복 cwd 건너뜀 / 재시도·쿨다운·최대 3개)
- [ ] 구현 `scan_agents`, `update_registry`, `classify_gone`, `recover(cfg, state_dir, spawn, evidence)`
- [ ] 통과 확인, 커밋

### Task 3: swap — bin/orphan-sweeper-swap, swapreclaim.py, tests/test_swap.py
- [ ] 실패 테스트(조건 판정 / 래퍼 조건 미충족 시 swapoff 미호출 / swapoff 실패 시 swapon 호출)
- [ ] 구현, 통과 확인, 커밋

### Task 4: 통합 — sweeper.py, config.toml, systemd/, install.sh
- [ ] sweeper.py에서 모듈 호출·kills 원장 기록·`--recover-only`·`--no-tmpclean/--no-recover/--no-swap`
- [ ] config.toml 섹션, recover 서비스/타이머, install.sh `--with-swap`, 서비스 하드닝 조정
- [ ] 기존 테스트 22항목 + 신규 전부 통과, dry-run 실측, 커밋

### Task 5: README·CHANGELOG 개편, 커밋
