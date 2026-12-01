# orphan-sweeper

에이전트(pi/codex/agy/opencode)와 개발 서버(`wrangler dev`, `workerd`, `vite` …)가
**부모가 죽은 뒤에도 남아 메모리·스왑·CPU를 계속 붙잡는 문제**를 자동으로 정리한다.

2026-12-01 수동 청소 기록이 근거다: `wrangler dev` 14세트, `workerd` 29개, 고아 `pytest`,
`http.server`, 브라우저 에이전트 chrome 등이 최대 3.8일간 방치되어 6.7GB를 점유했다.

## 무엇을 죽이는가 — 7개 게이트를 **모두** 통과해야 한다

| # | 게이트 | 이유 |
|---|---|---|
| 1 | **고아**: `ppid`가 사용자 systemd 매니저 | 부모가 이미 죽었다는 유일한 확실한 신호 |
| 2 | **분류**: `config.toml` `[targets]` 패턴에 걸림 | "모든 고아"를 잡으면 VPN·DB·시스템 데몬까지 죽는다 |
| 3 | **유휴(실측)**: 6초 간격 두 번 재서 CPU 틱 증가 0 | 순간적으로 쉬는 것과 방치된 것을 구분 |
| 4 | **누적 비율**: 경과 대비 누적 CPU < 1% | 오래 살았지만 일하는 프로세스 제외 |
| 5 | **systemd 유닛 아님**: cgroup에 `.service` 없음 | `herdr-persistent`, `app-server` 같은 정상 서비스 보호 |
| 6 | **터미널 없음**: `tty_nr == 0` | 사용자가 화면에서 보고 있는 프로세스 보호 |
| 7 | **통신 없음**: ESTABLISHED 소켓 없음 | 지금 누군가 쓰고 있는 서버 보호 |

추가로: 나이 60분 미만 제외, 보호 패턴(`[protect]`), 자기 조상/자손 제외,
실행 1회당 최대 200개 상한.

## 설치 / 제거

```bash
./install.sh --dry-run    # 무엇이 설치되고 지금 무엇이 지워질지 확인
./install.sh              # systemd 사용자 타이머 설치 + 1회 실행
./install.sh --uninstall  # 타이머·유닛 제거 (폴더·로그는 유지)
```

설치되면 유닛 2개가 생긴다.

```
~/.config/systemd/user/orphan-sweeper.service
~/.config/systemd/user/orphan-sweeper.timer     ← 매일 04:30 + 부팅 10분 후
```

## 수동 실행

```bash
./sweeper.py --dry-run        # 보고만
./sweeper.py                  # 실제 종료 (config mode=kill)
./sweeper.py --json           # 기계 판독
./sweeper.py --min-age 10 --min-rss 0   # 임계값 임시 완화 (테스트용)
```

## 설정 — `config.toml`

```toml
[general]
mode = "kill"                 # "report"로 바꾸면 절대 죽이지 않고 기록만
min_age_minutes = 60
idle_sample_seconds = 6
max_kills_per_run = 200

[targets] patterns = [...]    # 청소 후보로 볼 명령행 (여기 없으면 절대 안 죽는다)
[protect] patterns = [...]    # targets에 걸려도 무조건 살려둘 것
```

바꾼 뒤 재설치 불필요 — 다음 실행부터 적용된다.
**새 도구를 쓰기 시작했는데 그것까지 정리된다면 `[protect]`에 추가**하는 것이 가장 빠른 대응이다.

## 로그

```
logs/sweeper-YYYY-MM-DD.log   사람이 읽는 줄 단위 기록 (무엇을 왜 죽였는지)
logs/history.jsonl            실행별 요약 (candidates / killed / freed_mb)
journalctl --user -u orphan-sweeper.service -n 50
```

## 테스트

```bash
python3 tests/test_sweeper.py
```

진짜 고아(A) · 고아지만 비대상(B) · 대상이지만 부모 생존(C) 3개를 만들어
`dry-run 미검출/검출`, `실제 종료`, `생존`, `멱등성` 9개 항목을 확인한다.

## 이 도구가 잡지 못하는 것 (의도된 한계)

- **부모가 살아있는 유휴 세션** — tmux 창에 3.8일 붙어 있던 `pi` 세션은 부모(bash)가 살아
  있어서 고아가 아니다. 이건 `tmux` 창을 닫거나 세션을 종료해야 정리된다.
  (자동으로 잡으려면 "사용자가 안 보는 터미널"을 판정해야 하는데, 오탐 위험이 커서 넣지 않았다.)
- **스왑 회수** — 프로세스를 죽여도 커널이 스왑을 즉시 반환하지 않는다.
  완전히 되돌리려면 `sudo swapoff -a && sudo swapon -a` (root 필요).

## 근거 기록

- 수동 청소: `~/brain/06_Agents/01_Sessions/2026-12-01/20261201-45-*`, `20261201-47-*`
- `codebuddy`(WorkBuddy 게이트웨이) 제거: `20261201-48-*`
