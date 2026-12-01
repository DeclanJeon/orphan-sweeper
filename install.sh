#!/usr/bin/env bash
# orphan-sweeper 설치/제거 스크립트
#   ./install.sh            설치 + 타이머 활성화
#   ./install.sh --dry-run  무엇이 설치될지만 확인
#   ./install.sh --uninstall 타이머/유닛 제거
set -euo pipefail

PROJECT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
TIMER=orphan-sweeper.timer
SERVICE=orphan-sweeper.service
PY=/usr/bin/python3

log()  { printf '  %s\n' "$*"; }
fail() { printf '\n  ✗ %s\n' "$*" >&2; exit 1; }

MODE=install
for arg in "$@"; do
  case "$arg" in
    --dry-run)   MODE=dry ;;
    --uninstall) MODE=uninstall ;;
    -h|--help)   sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) fail "알 수 없는 옵션: $arg" ;;
  esac
done

# ── 제거 ─────────────────────────────────────────────────────────
if [ "$MODE" = uninstall ]; then
  echo "orphan-sweeper 제거"
  systemctl --user disable --now "$TIMER" 2>/dev/null || true
  rm -f "$UNIT_DIR/$TIMER" "$UNIT_DIR/$SERVICE"
  systemctl --user daemon-reload
  log "유닛 제거 완료 (프로젝트 폴더와 로그는 남겨둠)"
  exit 0
fi

# ── 사전 점검 ────────────────────────────────────────────────────
echo "orphan-sweeper 설치"
[ -x /usr/bin/systemctl ] || fail "systemd 필요"
[ -x "$PY" ] || fail "$PY 없음"
"$PY" -c 'import sys, tomllib; assert sys.version_info >= (3, 11)' \
  || fail "python 3.11 이상 필요 (tomllib)"
[ -f "$PROJECT/sweeper.py" ] || fail "sweeper.py 없음"
[ -f "$PROJECT/config.toml" ] || fail "config.toml 없음"
log "python $($PY -V 2>&1 | cut -d' ' -f2), 프로젝트 $PROJECT"

if [ "$MODE" = dry ]; then
  log "[dry-run] $UNIT_DIR/$TIMER 와 $SERVICE 를 생성하고 타이머를 켤 예정"
  log "[dry-run] 지금 청소하면 아래가 대상:"
  "$PY" "$PROJECT/sweeper.py" --dry-run || true
  exit 0
fi

# ── 유닛 설치 ────────────────────────────────────────────────────
mkdir -p "$UNIT_DIR"
for u in "$TIMER" "$SERVICE"; do
  sed "s|@PROJECT@|$PROJECT|g" "$PROJECT/systemd/$u" > "$UNIT_DIR/$u"
  log "설치: $UNIT_DIR/$u"
done

systemctl --user daemon-reload
systemctl --user enable --now "$TIMER" >/dev/null
systemctl --user restart "$TIMER" >/dev/null 2>&1 || true

# ── 검증 ─────────────────────────────────────────────────────────
echo
echo "검증"
systemctl --user is-enabled "$TIMER" 2>/dev/null | sed 's/^/  타이머 enabled: /' || true
systemctl --user is-active  "$TIMER" 2>/dev/null | sed 's/^/  타이머 active : /' || true
systemctl --user list-timers "$TIMER" --no-pager 2>/dev/null | sed -n '2p' | sed 's/^/  다음 실행: /' || true

echo
echo "지금 한 번 실제로 돌려봅니다 (기본은 보고만 하려면 config.toml mode=report)"
"$PY" "$PROJECT/sweeper.py" || true

echo
echo "완료. 로그: $PROJECT/logs/"
