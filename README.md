<p align="center">
  <img src="assets/banner.png" alt="orphan-sweeper" width="100%">
</p>

<p align="center">
  <img src="assets/icon-small.png" alt="" width="72" height="72">
</p>

<h1 align="center">orphan-sweeper</h1>

<p align="center">
  <b>AI 코딩 에이전트가 남긴 잔해를 증거가 있을 때만 치우고, 메모리를 되찾고, 죽은 세션은 되살린다.</b>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-f5a623" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-linux%20%2B%20systemd-2b343f" alt="Linux + systemd">
  <img src="https://img.shields.io/badge/dependencies-0-3c8f5a" alt="Zero dependencies">
  <img src="https://img.shields.io/badge/tests-66%20passing-3c8f5a" alt="66 tests">
  <img src="https://img.shields.io/badge/root-스왑%20래퍼만-2b343f" alt="root only for the swap wrapper">
</p>

---

AI 코딩 에이전트(`pi`, `codex`, `claude`, `gemini`, `opencode` …)는 세션마다 MCP 서버와 개발 서버를 띄웁니다.
세션이 비정상 종료되면 그 자식들은 **부모 없이 살아남아** 메모리·스왑·CPU를 붙잡고, `/tmp`(tmpfs)는 조용히 RAM을 먹고,
메모리가 모자라 에이전트가 OOM으로 죽으면 하던 작업이 사라집니다.

`orphan-sweeper`는 이 세 문제를 한 번에 다룹니다.

| | 기능 | 한 줄 요약 |
|---|---|---|
| 🧹 | **고아 프로세스 정리** | 7개 안전 게이트를 모두 통과한 잔해만 종료 |
| 🗑️ | **`/tmp` 청소** | tmpfs는 곧 RAM — 오래되고 열려 있지 않은 내 파일만 삭제, 압박 시 큰 파일부터 |
| ♻️ | **에이전트 세션 복구** | OOM·비정상 재부팅으로 죽은 터미널 세션을 새 터미널에서 이어받기 |
| 💾 | **스왑 회수** | 조건이 맞을 때만 `swapoff -a && swapon -a`를 root 래퍼로 실행 |

```
orphan-sweeper  mode=kill  후보 3개
  [종료] pid=1048796   MainThread   age=   86.9m rss=   69.6MB swap=   12.4MB cpu=0.08%
         node --import .../vite/src/index.ts
  [종료] pid=1821439   codex        age= 5598.5m rss=  183.8MB swap=  124.1MB cpu=0.67%
         codex app-server --stdio
  → 종료 2개 / 회수 307.5MB (RSS 253.4 + 스왑 136.5) / 12.3s
  /tmp  412건 / 682.3MB 정리
  스왑  회수 실행: 조건 충족
```

## 목차

[왜 필요한가](#왜-필요한가) · [설치](#설치) · [사용](#사용) · [고아 프로세스 정리](#-고아-프로세스-정리) · [/tmp 청소](#-tmp-청소) · [세션 복구](#-에이전트-세션-복구) · [스왑 회수](#-스왑-회수) · [설정](#설정) · [기록](#기록) · [테스트](#테스트) · [한계](#의도된-한계)

## 왜 필요한가

한 개발 머신에서 실제로 관측한 값입니다.

| 관측 | 규모 |
|---|---|
| 부모가 죽고 남은 `wrangler dev` / `workerd` 세트 | 14세트 / 29 프로세스 / **6.7GB** |
| 3.8일간 방치된 에이전트 세션 5개 + 딸린 MCP 스택 | 258 프로세스 |
| 브라우저 자동화용 headless Chrome (15시간 방치) | 843MB |
| 스왑 사용률 | **8.0GiB / 8.0GiB (100%)** |
| `/tmp`(tmpfs) 점유 | 4.6GB — 파일이 곧 RAM |

그렇다고 “고아 프로세스 전부”를 죽이면 VPN 데몬·DB·시스템 서비스까지 죽습니다.
그래서 모든 모듈은 **증거가 있을 때만** 움직이고, 모듈마다 끄는 스위치와 dry-run이 있습니다.

## 설치

```bash
git clone https://github.com/DeclanJeon/orphan-sweeper.git
cd orphan-sweeper

./install.sh --dry-run     # 무엇이 설치되고, 지금 무엇이 정리될지 확인
./install.sh               # systemd 사용자 타이머 2개 설치 + 1회 실행
./install.sh --with-swap   # (선택) 스왑 회수용 root 래퍼 + sudoers — sudo 비밀번호 필요
```

```
~/.config/systemd/user/orphan-sweeper.{service,timer}           ← 2시간마다(:15) + 부팅 10분 후
~/.config/systemd/user/orphan-sweeper-recover.{service,timer}   ← 세션 복구 감시, 5분마다
/usr/local/sbin/orphan-sweeper-swap       (--with-swap, root:root 0755)
/etc/sudoers.d/orphan-sweeper             (--with-swap, 이 경로 하나만 NOPASSWD)
```

요구사항: Linux + systemd 사용자 세션, Python **3.11+**(표준 라이브러리만), 스왑 회수 외에는 root 불필요.

## 사용

```bash
./sweeper.py --dry-run          # 보고만 — 아무것도 죽이거나 지우지 않음
./sweeper.py                    # 실제 실행 (고아 정리 → /tmp → 복구 → 스왑)
./sweeper.py --recover-only     # 세션 복구 감시만 (5분 타이머가 호출)
./sweeper.py --stats            # 누적 통계
./sweeper.py --json             # 기계 판독 출력
./sweeper.py --no-tmpclean --no-recover --no-swap --no-tmux   # 모듈별 끄기
./sweeper.py --min-age 10 --min-rss 0                         # 임계값 임시 완화

systemctl --user list-timers 'orphan-sweeper*'
journalctl --user -u orphan-sweeper.service -n 50
./install.sh --uninstall        # 타이머 제거 (폴더·로그는 유지)
```

처음 도입할 때는 `config.toml`의 `report_until = "2026-12-12"`로 **그날까지 관찰만** 하게 할 수 있습니다.

## 🧹 고아 프로세스 정리

### 안전 모델 — 7개 게이트를 전부 통과해야 종료

| # | 게이트 | 막아주는 사고 |
|---|---|---|
| 1 | **고아**: `ppid`가 사용자 systemd 매니저 | 부모가 살아있는 프로세스 |
| 2 | **분류**: `[targets]` 패턴 매칭 | VPN·DB·시스템 데몬 대량 종료 |
| 3 | **실측 유휴**: 6초 간격 **3회** 샘플 모두 CPU 틱 증가 0 | 주기적으로 rebuild하는 watcher 오탐 |
| 4 | **누적 비율**: 경과 대비 누적 CPU < 1% | 오래 살았지만 실제로 일하는 프로세스 |
| 5 | **systemd 유닛 아님**: cgroup에 `.service` 없음 | 정상 장기 서비스 |
| 6 | **터미널 없음**: `tty_nr == 0` | 사용자가 화면에서 보고 있는 프로세스 |
| 7 | **통신 없음**: ESTABLISHED 소켓 없음 | 지금 누군가 접속해 쓰는 서버 |

추가 안전장치: 나이 60분 미만 제외 · `[protect]` 패턴 · 자기 조상/자손 제외 · 1회 최대 200개 ·
종료 직전 PID 재사용 재검증(`starttime`) · 자손도 cgroup/tty/uid 재검사 · `SIGTERM` → 5초 → `SIGKILL`.

### 무인 tmux 세션 (`[tmux]`)

부모(셸)가 살아있는 세션은 고아가 아니므로 별도로 판단합니다. `session_attached == 0` + `idle_hours`(6h) 이상 pane 활동 없음 +
샘플 전체 CPU 0 + `[tmux] patterns`(에이전트·MCP만)를 모두 만족할 때만, pane의 셸은 살리고 안의 트리만 종료합니다.
`vite`·`http.server`처럼 사용자가 일부러 띄운 서버는 제외합니다.

## 🗑️ `/tmp` 청소

`/tmp`가 tmpfs라면 파일 하나하나가 RAM입니다. `tmpclean`은 **안 쓰는 것이 확실한 내 파일**만 지웁니다.

| 안전 규칙 | 내용 |
|---|---|
| 소유·범위 | 내 uid, `/tmp`와 같은 파일시스템, `lstat` 기준 — **심볼릭 링크는 따라가지 않음** |
| 종류 | 일반 파일·심볼릭 링크·빈 디렉터리만 (소켓·FIFO·장치 제외) |
| 사용 중 | 어떤 프로세스든 열었거나(`fd`·`mmap`·`cwd`) 하면 제외 |
| 보호 | `tmux-*` · `.X11-unix` · `ssh-*` · `systemd-*` … + `exclude` 정규식 |

| 모드 | 조건 | 동작 |
|---|---|---|
| 평상시 | — | mtime·atime이 **24시간** 넘은 것만 삭제 |
| 압박 | `/tmp` 사용률 ≥ 70% | 기준을 **2시간**으로 낮추고 **큰 파일부터**, 60% 미만이 되면 중단 |

## ♻️ 에이전트 세션 복구

tmux가 아닌 **일반 터미널(Ptyxis 등)**에서 돌던 에이전트가 OOM이나 비정상 재부팅으로 사라지면,
감시기가 감지해서 **새 터미널을 열어 같은 디렉터리에서 세션을 이어받습니다.**

```
5분마다 recover 감시
   ├─ 살아있는 에이전트 스캔 → state/agents.json 장부 갱신  (pid·starttime·cwd·cgroup·boot_id)
   ├─ 장부에는 있는데 사라진 에이전트 분류
   │     ├─ sweeper가 직접 종료함 (state/kills.jsonl)           → 복구 안 함
   │     ├─ OOM 증거 (커널 Killed process / systemd-oomd)       → 복구 ✅
   │     ├─ 이전 부팅이 정상 종료되지 않음                      → 복구 ✅
   │     └─ 그 외 (사용자가 /exit, 터미널 닫기)                 → 복구 안 함
   └─ 새 터미널에서 `cd <cwd> && <resume 명령>`
```

| 에이전트 | 재개 명령 (`config.toml`에서 수정) |
|---|---|
| pi | `pi -c` |
| claude | `claude --continue` |
| codex | `codex resume --last` |
| opencode | `opencode --continue` |
| gemini | `gemini --resume latest` *(미설치라 미검증)* |

폭주 방지: 세션당 최대 **2회**, 재시도 간격 **30분**, 한 번에 최대 **3개** 터미널. 같은 cwd에 이미 같은 에이전트가 떠 있으면 건너뜁니다.
systemd 서비스 아래에서 도는 에이전트(`.service` cgroup)는 서비스가 재시작하므로 감시하지 않습니다.

> 복구는 **이어하기 명령을 실행**할 뿐, 에이전트가 하던 작업을 자동으로 계속 진행시키는지는 각 에이전트의 resume 동작에 달려 있습니다.

## 💾 스왑 회수

프로세스를 종료해도 커널은 스왑을 곧바로 돌려주지 않습니다. 조건이 맞을 때만 `swapoff -a && swapon -a`로 RAM으로 되돌립니다.

| 조건 (모두 충족) | 기본값 |
|---|---|
| 스왑 사용률 | ≥ 30% |
| 가용 RAM | ≥ 스왑 사용량 × 1.5 + 2048MB |
| 메모리 압박 PSI `some avg10` | < 10% |
| 마지막 실행 후 | 6시간 경과 |
| 모드 | `kill` (dry-run·report에서는 판정만) |

`./install.sh --with-swap`이 설치하는 래퍼는 이렇게 동작합니다.

- **root 소유 복사본**을 `/usr/local/sbin`에 설치 — 사용자 쓰기 가능한 파일을 sudo로 실행하지 않습니다.
- sudoers는 `사용자 ALL=(root) NOPASSWD: /usr/local/sbin/orphan-sweeper-swap` **한 줄**, `visudo -c` 검증 후 설치.
- 인자를 받지 않고 `PATH`를 고정하며, 실행 직전에 **조건을 스스로 재검증**합니다.
- `swapoff`가 실패하거나 시간 초과여도 **반드시 `swapon -a`로 복구**합니다.
- 래퍼가 없으면 경고만 남깁니다. 제거: `sudo rm -f /usr/local/sbin/orphan-sweeper-swap /etc/sudoers.d/orphan-sweeper`

## 설정

`config.toml`을 고치면 다음 실행부터 적용됩니다(재설치 불필요).

```toml
[general]
mode = "kill"                 # "report" = 절대 죽이지 않고 기록만
min_age_minutes = 60
idle_samples = 3              # 3회 모두 CPU 증가 0이어야 유휴
max_kills_per_run = 200
swap_warn_pct = 90
report_until = ""             # "2026-12-12" — 그날까지 보고만

[tmpclean]
enabled = true
min_age_hours = 24
pressure_pct = 70             # 이 이상이면 압박 모드
pressure_age_hours = 2
target_pct = 60
exclude = []                  # 경로 정규식 — 절대 지우지 않음

[recover]
enabled = true
max_retries = 2
cooldown_minutes = 30
max_per_run = 3
terminal = ["ptyxis", "--new-window", "-d", "{cwd}", "--", "bash", "-lc", "{cmd}; exec bash"]
[recover.agents.pi]
match = '(^|/)pi( |$)'
exclude = 'app-server|--mode (rpc|json)|mcp'
resume = "pi -c"

[swap]
enabled = true
trigger_pct = 30
ram_factor = 1.5
headroom_mb = 2048
max_psi = 10.0
cooldown_hours = 6

[targets]  patterns = [...]   # 청소 후보로 볼 명령행
[protect]  patterns = [...]   # targets에 걸려도 무조건 살려둘 것
[tmux]     enabled = true     # 무인 tmux 세션 정리
```

새 도구를 쓰기 시작했는데 그 도구까지 정리된다면 **`[protect]`에 패턴 한 줄 추가**가 가장 빠른 대응입니다.
섹션이 없는 구버전 `config.toml`에서는 새 모듈(`tmpclean`·`recover`·`swap`)이 **꺼진 채로** 동작합니다.

## 기록

```
logs/sweeper-YYYY-MM-DD.log   사람이 읽는 기록 (무엇을, 왜, 얼마나 / 에이전트 소멸·복구 / /tmp / 스왑)
logs/history.jsonl            실행별 요약 (freed_rss_mb / freed_swap_mb / tmpclean / recover / swap)
state/agents.json             살아있는 에이전트 장부
state/pending.json            복구 대기열 (재시도 횟수)
state/kills.jsonl             sweeper가 종료한 프로세스 원장 — 복구 제외 판단에 사용
state/swap.json               마지막 스왑 회수 시각
```

회수량은 **RSS + 스왑**을 함께 셉니다. `--stats`로 일별·분류별 집계를 볼 수 있습니다.

## 테스트

```bash
for t in tests/test_*.py; do python3 "$t"; done
```

| 파일 | 항목 | 검증 |
|---|---|---|
| `test_sweeper.py` | 13 | 진짜 고아 생성 → 검출·종료·생존·멱등성·PID 재사용·로그 회전 |
| `test_gates.py` | 9 | 게이트 5·6·7 + 무인 tmux (실제 소켓·tmux 세션) |
| `test_tmpclean.py` | 14 | 임시 디렉터리: 심볼릭 링크 불추적·열린 파일 보존·압박 모드·dry-run |
| `test_recover.py` | 15 | OOM/재부팅/sweeper 종료/정상 종료 분류·중복 cwd·재시도·쿨다운·1회 상한·/proc 스캔 |
| `test_swap.py` | 15 | 판정 로직 + 래퍼(스텁 `swapoff`/`swapon`): 조건 미충족 시 미호출·실패 시 `swapon` 복구 |

모든 테스트는 임시 디렉터리·합성 데이터·전용 config로 격리되어 실제 프로세스, 실제 `/tmp`, 실제 스왑을 건드리지 않습니다.

## 의도된 한계

- **붙어 있는(attached) tmux 세션** 안의 방치된 에이전트 — 누가 보고 있는 세션은 건드리지 않습니다.
- **`systemd` 유닛이 관리하는 프로세스** — 게이트 5가 보호하므로 잡지 않습니다.
- **사용자가 정상 종료한 세션은 복구하지 않습니다.** 증거 없는 소멸은 의도된 종료로 봅니다.
- 복구 감지는 `journalctl` 읽기 권한(`adm`/`systemd-journal` 그룹)이 필요합니다. 없으면 “증거 없음”으로 처리해 복구하지 않습니다.
- 스왑 회수는 root 래퍼가 설치되어야 동작합니다.
- Wayland/X11 세션이 없으면(SSH 전용 등) 복구 터미널을 열지 못하고 알림만 남깁니다.

## 저장소 자산

| 파일 | 쓰임 |
|---|---|
| `assets/banner.png` / `banner.svg` | README 상단 배너 2560×640 / 벡터 원본 |
| `assets/banner-ai.webp` / `banner-ai.jpg` | 16:9 AI 배너 / 소셜 프리뷰용 1280×720 |
| `assets/icon.png` / `icon-small.png` | 저장소 아이콘 512 / 128 |

## 변경 이력

[CHANGELOG.md](CHANGELOG.md) 참고.

## 라이선스

MIT — [LICENSE](LICENSE) 참고.
