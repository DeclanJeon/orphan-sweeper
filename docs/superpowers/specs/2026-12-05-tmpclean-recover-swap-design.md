# orphan-sweeper v4 설계 — /tmp 청소 · 에이전트 복구 · 스왑 회수

승인: 2026-12-05 (복구 자율도 = b, 스왑 권한 = sudoers 래퍼)

## 목표
기존 7게이트 종료기는 그대로 두고, 독립 모듈 3개를 추가한다. 각 모듈은 `config.toml`에
enable 스위치가 있고 `--dry-run`/`report_until`을 따른다.

## 1. `/tmp` 청소 (`tmpclean.py`, `[tmpclean]`)
`/tmp`는 tmpfs(=RAM)이므로 청소가 곧 메모리 확보다.
- 대상: 내 uid 소유, `/tmp`와 같은 st_dev, `lstat` 기준(심볼릭 링크 불추적). 일반 파일·심볼릭 링크·빈 디렉터리만.
- 제외: 열려 있는 파일(`/proc/*/fd`·`maps`·`cwd`), 소켓·FIFO·장치, 최상위 보호 이름(`tmux-*`, `.X11-unix`, `ssh-*`, `systemd-*` …), `exclude` 패턴.
- 평상시: mtime·atime·ctime 모두 `min_age_hours`(24h) 초과.
- 압박 시(사용률 ≥ `pressure_pct` 70%): 기준을 `pressure_age_hours`(2h)로 낮추고 큰 파일부터, 사용률이 `target_pct` 60% 미만이 되면 중단.
- 1회 최대 `max_removals`건. 회수량은 history.jsonl에 기록.

## 2. 죽은 에이전트 세션 복구 (`recover.py`, `[recover]`)
tmux가 아닌 일반 터미널(Ptyxis) 에이전트가 대상이다. 터미널이 같이 닫히므로 "새 터미널을 열어 이어받기"로 복구한다.
- 장부 `state/agents.json`: 살아 있는 에이전트(tty 있음, `[recover.agents.*] match` 일치, `exclude` 불일치)의
  pid·starttime·cwd·세션 파일·cgroup·boot_id·last_seen을 매 실행 갱신.
- 사라진 항목을 분류한다. 복구하는 것은 **비정상 종료**뿐:
  - sweeper가 직접 종료(`state/kills.jsonl` 원장)했으면 의도된 종료 → 복구 안 함.
  - OOM 증거(커널 `Killed process <pid>` 또는 systemd-oomd가 해당 cgroup을 종료) → 복구.
  - boot_id가 바뀌었고 이전 부팅이 정상 종료되지 않음 → 복구.
  - 그 외(사용자가 /exit, 터미널 닫기) → 복구 안 함.
- 이미 같은 cwd에 같은 종류의 새 에이전트가 떠 있으면 건너뜀. 세션당 최대 `max_retries`(2)회, 쿨다운 `cooldown_minutes`(30), 1회 최대 `max_per_run`(3).
- 복구: `terminal` 설정으로 새 창을 열어 `cd <cwd> && <resume 명령>`. 에이전트별 재개 명령은 설정(pi `pi -c`, codex `codex resume --last`, claude `claude --continue`).
- 감시 주기 5분: 별도 `orphan-sweeper-recover.timer`가 `sweeper.py --recover-only`를 호출.
- 복구 불가(DISPLAY 없음 등)면 알림만.

## 3. 스왑 회수 (`swapreclaim.py`, `[swap]`, `bin/orphan-sweeper-swap`)
- 조건(모두): 스왑 사용률 ≥ `trigger_pct`, 가용 RAM ≥ 스왑 사용량 × `ram_factor` + `headroom_mb`, PSI memory some avg10 < `max_psi`, 마지막 실행 후 `cooldown_hours` 경과, mode=kill.
- 실행: `sudo -n /usr/local/sbin/orphan-sweeper-swap`. 래퍼는 root 소유·인자 없음·PATH 고정이며 **자체적으로 조건을 재검증**하고
  `swapoff -a` 실패 시에도 반드시 `swapon -a`로 복구한다.
- 설치: `./install.sh --with-swap`이 래퍼를 `/usr/local/sbin`에 root:root로 복사하고 `/etc/sudoers.d/orphan-sweeper`(해당 경로 한 개만 NOPASSWD)를 `visudo -c` 검증 후 설치. sudo 비밀번호는 사용자가 직접 입력.
- 권한 없으면 경고만(기존 동작).
- 유닛 변경: `NoNewPrivileges`(sudo 차단)와 `PrivateTmp`(/tmp 격리)를 sweeper 서비스에서 제거.

## 5. README
GitHub 스타일 전면 개편: 배너·배지·기능 표·모듈별 설정·한계 갱신. 기존 자산(assets/) 재사용.
