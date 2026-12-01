<p align="center">
  <img src="assets/banner.png" alt="orphan-sweeper" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-f5a623" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-linux%20%2B%20systemd-2b343f" alt="Linux + systemd">
  <img src="https://img.shields.io/badge/dependencies-0-3c8f5a" alt="Zero dependencies">
  <img src="https://img.shields.io/badge/root%20권한-불필요-2b343f" alt="No root required">
</p>

> 에이전트와 개발 서버가 남긴 잔해를, **확실한 증거가 있을 때만** 정리하는 systemd 타이머.

AI 코딩 에이전트(`pi`, `codex`, `gemini`, `opencode` …)는 세션마다 MCP 서버와 개발 서버를 띄운다.
세션이 비정상 종료되면 그 자식들은 **부모 없이 살아남아** 메모리·스왑·CPU를 계속 붙잡는다.
`orphan-sweeper`는 2시간마다 돌면서 그런 프로세스만 골라 종료한다.

```
orphan-sweeper  mode=kill  후보 3개
  [종료] pid=1048796   MainThread   age=   86.9m rss=   69.6MB swap=   12.4MB cpu=0.08%
         node --import .../vite/src/index.ts
  [종료] pid=1821439   codex        age= 5598.5m rss=  183.8MB swap=  124.1MB cpu=0.67%
         codex app-server --stdio
  → 종료 2개 / 회수 307.5MB (RSS 253.4 + 스왑 136.5) / 12.3s
```

## 왜 필요한가

한 개발 머신에서 실제로 관측한 값이다.

| 관측 | 규모 |
|---|---|
| 부모가 죽고 남은 `wrangler dev` / `workerd` 세트 | 14세트 / 29 프로세스 / **6.7GB** |
| 3.8일간 방치된 에이전트 세션 5개 + 딸린 MCP 스택 | 258 프로세스 |
| 브라우저 자동화용 headless Chrome (15시간 방치) | 843MB |
| 스왑 사용률 | **8.0GiB / 8.0GiB (100%)** |

아무것도 하지 않으면 이 잔해는 재부팅까지 남는다. 그렇다고 "고아 프로세스 전부"를 죽이면
VPN 데몬·DB·시스템 서비스까지 죽는다. 그래서 **7개 게이트를 모두 통과한 것만** 종료한다.

## 안전 모델 — 7개 게이트를 전부 통과해야 종료

| # | 게이트 | 막아주는 사고 |
|---|---|---|
| 1 | **고아**: `ppid`가 사용자 systemd 매니저 | 부모가 살아있는 프로세스 |
| 2 | **분류**: `config.toml` `[targets]` 패턴 매칭 | VPN·DB·시스템 데몬 대량 종료 |
| 3 | **실측 유휴**: 6초 간격 **3회** 샘플 모두 CPU 틱 증가 0 | 주기적으로 rebuild하는 watcher 오탐 |
| 4 | **누적 비율**: 경과 대비 누적 CPU < 1% | 오래 살았지만 실제로 일하는 프로세스 |
| 5 | **systemd 유닛 아님**: cgroup에 `.service` 없음 | 정상 장기 서비스 (게이트웨이·워처 등) |
| 6 | **터미널 없음**: `tty_nr == 0` | 사용자가 화면에서 보고 있는 프로세스 |
| 7 | **통신 없음**: ESTABLISHED 소켓 없음 | 지금 누군가 접속해 쓰는 서버 |

추가 안전장치:

- 나이 60분 미만 제외, `[protect]` 패턴, 자기 자신의 조상/자손 제외
- 실행 1회당 최대 200개 상한 (규칙이 깨졌을 때의 대량 종료 방지)
- **종료 직전 PID 재사용 재검증** (`starttime` 비교) — 평가 후 다른 프로세스가 된 경우 중단
- 자손도 cgroup·tty·uid를 다시 검사한 뒤에만 포함
- `SIGTERM` → 5초 → `SIGKILL` 순서

## 요구사항

- Linux + systemd (사용자 세션)
- Python **3.11+** (표준 라이브러리만 사용, 외부 의존성 없음)
- root 불필요

## 설치

```bash
git clone https://github.com/DeclanJeon/orphan-sweeper.git
cd orphan-sweeper

./install.sh --dry-run    # 무엇이 설치되고, 지금 무엇이 지워질지 확인
./install.sh              # systemd 사용자 타이머 설치 + 1회 실행
```

설치되는 것:

```
~/.config/systemd/user/orphan-sweeper.service
~/.config/systemd/user/orphan-sweeper.timer   ← 2시간마다 (:15) + 부팅 10분 후
```

## 사용

```bash
./sweeper.py --dry-run        # 보고만 (아무것도 죽이지 않음)
./sweeper.py                  # 실제 실행
./sweeper.py --stats          # 누적 통계 (history.jsonl 집계)
./sweeper.py --json           # 기계 판독 출력
./sweeper.py --no-tmux        # 무인 tmux 세션 정리 끄기
./sweeper.py --min-age 10 --min-rss 0   # 임계값 임시 완화

systemctl --user list-timers orphan-sweeper.timer
journalctl --user -u orphan-sweeper.service -n 50
./install.sh --uninstall      # 타이머 제거 (폴더·로그는 유지)
```

`--stats` 출력 예:

```
실행 13회 (종료가 발생한 실행 4회)
  누적 종료 87 프로세스 / 회수 6240MB (스왑 1840MB)
  마지막 실행: 2026-12-02 00:16:15 — mode=kill, 후보 2개

  날짜        실행  종료  회수
  2026-12-01    13     0      0MB
```

처음 도입할 때는 `config.toml`의 `report_until`에 날짜를 넣어 **그날까지 관찰만** 하게 할 수 있다.

```toml
report_until = "2026-12-08"   # 이 날짜까지는 kill 대신 보고만
```

## 설정 — `config.toml`

```toml
[general]
mode = "kill"                 # "report" = 절대 죽이지 않고 기록만
min_age_minutes = 60
idle_sample_seconds = 6
idle_samples = 3              # 3회 모두 CPU 증가 0이어야 유휴
grace_seconds = 5
min_rss_mb = 1
max_kills_per_run = 200
log_max_bytes = 1048576       # 1MB 넘으면 sweeper.log.1로 회전
notify = true                 # 종료·경고 시 데스크톱 알림
swap_warn_pct = 90            # 스왑 사용률이 이 값을 넘으면 경고
report_until = ""             # "2026-12-08" 처럼 날짜를 넣으면 그날까지 보고만

[thresholds]
max_cpu_ratio = 0.01          # 경과 대비 누적 CPU 1% 이상이면 "일하는 중"

[targets]  patterns = [...]   # 청소 후보로 볼 명령행
[protect]  patterns = [...]   # targets에 걸려도 무조건 살려둘 것

[tmux]
enabled = true
idle_hours = 6                # cliend 0 + pane 활동이 이 시간 이상 오래됨
patterns = [...]              # 무인 세션에서도 지울 대상 = 에이전트·MCP만
```

바꾼 뒤 재설치할 필요는 없다. 다음 실행부터 적용된다.
새 도구를 쓰기 시작했는데 그 도구까지 정리된다면 **`[protect]`에 패턴 한 줄 추가**가 가장 빠른 대응이다.

## 무인 tmux 세션 정리 (`[tmux]`)

부모(셸)가 살아있는 세션은 고아가 아니라서 게이트 1로는 잡히지 않는다.
그래서 별도 모듈이 **“아무도 안 보는 tmux 세션”**만 다르게 판단한다.

| 조건 | 내용 |
|---|---|
| `#{session_attached} == 0` | 그 세션에 붙은 tmux 클라이언트가 0명 |
| `#{pane_activity}` 경과 | `idle_hours`(기본 6시간) 이상 pane 활동 없음 |
| 샘플 전체 CPU 0 | 진짜로 멈춰 있는지 재확인 |
| `[tmux] patterns` | **에이전트·MCP만** — 이 목록에 없는 것은 절대 안 건드림 |

tmux 모드에서는 pty가 살아있으므로 게이트 6(tty) 대신 “클라이언트 0명”을 쓴다.
종료할 때는 **pane의 셀은 살리고 그 안의 에이전트 트리만** 종료해서, pane은 프롬프트로 돌아온다.

`http.server`·`vite`·`wrangler` 처럼 사용자가 일부러 오래 띄워둔 서버는
에이전트 잔해와 구별할 수 없으므로 무인 세션이라도 **대상에서 제외**한다.

## 기록

```
logs/sweeper-YYYY-MM-DD.log   사람이 읽는 줄 단위 기록 (무엇을, 왜, 얼마나)
logs/sweeper.log.1            1MB 초과 시 회전된 이전 로그
logs/history.jsonl            실행별 요약 (freed_rss_mb / freed_swap_mb 분리)
```

회수량은 **RSS + 스왑**을 함께 센다. RSS보다 스왑이 큰 프로세스가 있어 RSS만 세면
실제 회수량을 절반으로 과소평가한다.

## 테스트

```bash
python3 tests/test_sweeper.py   # 13항목 — 고아/분류/유휴/멱등성/PID 재사용/로그 회전
python3 tests/test_gates.py     #  9항목 — 게이트 5·6·7 + 무인 tmux 모듈
```

`test_sweeper.py`는 진짜 고아(A) · 고아지만 비대상(B) · 대상이지만 부모 생존(C)을 실제로 만들어
검출/미검출 · 실제 종료 · 생존 · 멱등성 · PID 재사용 거부 · 로그 회전을 확인한다.
전용 config로 `[targets]`를 테스트 프로세스로만 좁히므로 실행 중인 실제 프로세스를 건드리지 않는다.

`test_gates.py`는 tty·cgroup·ESTABLISHED 게이트를 합성 데이터와 **실제 소켓**으로 검증하고,
진짜 tmux 세션을 하나 만들어 "무인 세션의 에이전트는 잡고, 같은 pane의 일반 서버는 건너뛰는지" 본다.

```
[PASS] 게이트5: cgroup .service 는 거부
[PASS] 게이트7: 연결 후 ESTABLISHED 감지
[PASS] tmux: 무인 세션의 에이전트를 후보로 잡음
[PASS] tmux: 일반 서버는 후보에서 제외
전체 통과 (9/9)
```

## 잡지 못하는 것 (의도된 한계)

- **붙어 있는(attached) tmux 세션** 안의 방치된 에이전트 — 누가 보고 있는 세션은 건드리지 않는다.
- **스왑 즉시 회수** — 프로세스를 종료해도 커널이 스왑을 곧바로 반환하지 않는다.
  스왑이 `swap_warn_pct`를 넘으면 경고만 남기고, 완전히 되돌리려면 `sudo swapoff -a && sudo swapon -a` (root).
- **`systemd` 유닛이 관리하는 프로세스** — `Restart=on-failure` 재시작 루프도 게이트 5가 보호하므로 잡지 않는다
  (그런 것은 `systemctl --user restart`로 직접 고쳐야 한다).

## 동작 방식

```
snapshot ×3 (6초 간격)
   └─ /proc/*/stat, cmdline, status, cgroup, /proc/net/tcp
        │
        ├─ 게이트 1~7 통과한 후보만 추림
        │
        ├─ PID 재사용 재검증 → SIGTERM → 5초 → SIGKILL (트리 단위)
        │
        └─ logs/*.log + history.jsonl 기록
```

표준 라이브러리만 사용하며, 읽는 것은 `/proc`과 `/proc/net/{tcp,tcp6}` 뿐이다.
네트워크 요청, 파일 삭제, 설정 변경은 하지 않는다.

## 저장소 자산

| 파일 | 쓰임 |
|---|---|
| `assets/banner-ai.webp` | README 상단 배너 (1600×900, 54KB) |
| `assets/banner-ai.jpg` | 소셜 프리뷰용 1280×720 JPG (GitHub 1MB 제한 안전) |
| `assets/banner.svg` | 벡터 대체 배너 원본 — 텍스트·색을 코드로 고칠 때 |
| `assets/banner.png` | 벡터 배너 렌더본 (2560×640) |
| `assets/icon.png` / `icon-small.png` | 저장소 아이콘 512 / 128 |

배너를 바꾸려면 같은 경로의 파일만 교체하면 README는 그대로 동작한다.
벡터 배너 PNG 재생성 (SVG 수정 후):

```bash
printf '<style>html,body{margin:0;background:#0d1116}img{display:block;width:1280px;height:320px}</style><img src="%s">' \
  "$PWD/assets/banner.svg" > /tmp/banner.html

chrome --headless=new --hide-scrollbars --force-device-scale-factor=2 \
  --window-size=1280,320 --screenshot=assets/banner.png file:///tmp/banner.html
```

## 변경 이력

[CHANGELOG.md](CHANGELOG.md) 참고.

## 라이선스

MIT — [LICENSE](LICENSE) 참고.
