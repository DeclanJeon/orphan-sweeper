#!/usr/bin/env bash
# orphan-sweeper 설치/제거 스크립트
#   ./install.sh            설치 + 타이머 활성화
#   ./install.sh --dry-run  무엇이 설치될지만 확인
#   ./install.sh --uninstall 타이머/유닛 제거
#   ./install.sh --with-swap 스왑 회수용 root 래퍼 + sudoers 설치 (sudo 비밀번호 필요)
set -euo pipefail

PROJECT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
TIMER=orphan-sweeper.timer
SERVICE=orphan-sweeper.service
RTIMER=orphan-sweeper-recover.timer
RSERVICE=orphan-sweeper-recover.service
WRAPPER_DST=/usr/local/sbin/orphan-sweeper-swap
SUDOERS_DST=/etc/sudoers.d/orphan-sweeper
PY=/usr/bin/python3

log()  { printf '  %s\n' "$*"; }
fail() { printf '\n  ✗ %s\n' "$*" >&2; exit 1; }

MODE=install
for arg in "$@"; do
  case "$arg" in
    --dry-run)   MODE=dry ;;
    --uninstall) MODE=uninstall ;;
    --with-swap) MODE=swap ;;
    -h|--help)   sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) fail "알 수 없는 옵션: $arg" ;;
  esac
done

# ── 제거 ─────────────────────────────────────────────────────────
if [ "$MODE" = uninstall ]; then
  echo "orphan-sweeper 제거"
  systemctl --user disable --now "$TIMER" "$RTIMER" 2>/dev/null || true
  rm -f "$UNIT_DIR/$TIMER" "$UNIT_DIR/$SERVICE" "$UNIT_DIR/$RTIMER" "$UNIT_DIR/$RSERVICE"
  systemctl --user daemon-reload
  log "유닛 제거 완료 (프로젝트 폴더와 로그는 남겨둠)"
  if [ -e "$WRAPPER_DST" ] || [ -e "$SUDOERS_DST" ]; then
    log "스왑 래퍼가 남아 있습니다. 제거: sudo rm -f $WRAPPER_DST $SUDOERS_DST"
  fi
  exit 0
fi

# ── 스왑 래퍼 (root) ─────────────────────────────────────────────
if [ "$MODE" = swap ]; then
  echo "스왑 회수 래퍼 설치 (sudo 비밀번호가 필요합니다)"
  SRC="$PROJECT/bin/orphan-sweeper-swap"
  [ -f "$SRC" ] || fail "$SRC 없음"
  USER_NAME="$(id -un)"
  TMP="$(mktemp)"
  printf '%s ALL=(root) NOPASSWD: %s\n' "$USER_NAME" "$WRAPPER_DST" > "$TMP"
  sudo visudo -cf "$TMP" >/dev/null || { rm -f "$TMP"; fail "sudoers 문법 검증 실패"; }
  # 프로젝트 폴더(사용자 쓰기 가능)를 가리키는 링크가 아니라 root 소유 복사본을 쓴다
  sudo install -o root -g root -m 0755 "$SRC" "$WRAPPER_DST"
  sudo install -o root -g root -m 0440 "$TMP" "$SUDOERS_DST"
  rm -f "$TMP"
  log "설치: $WRAPPER_DST (root:root 0755)"
  log "설치: $SUDOERS_DST → $USER_NAME 은 이 경로 하나만 비밀번호 없이 실행"
  rc=0; sudo -n "$WRAPPER_DST" --help >/dev/null 2>&1 || rc=$?
  [ "$rc" -eq 64 ] && log "검증: 비밀번호 없이 호출 가능 (인자 거부=정상)" || log "검증 실패(rc=$rc) — sudoers 를 확인하세요"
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
  log "[dry-run] $UNIT_DIR 에 $TIMER·$SERVICE·$RTIMER·$RSERVICE 를 생성하고 타이머를 켤 예정"
  log "[dry-run] 지금 청소하면 아래가 대상:"
  "$PY" "$PROJECT/sweeper.py" --dry-run || true
  exit 0
fi

# ── 유닛 설치 ────────────────────────────────────────────────────
mkdir -p "$UNIT_DIR"
mkdir -p "$PROJECT/state"
for u in "$TIMER" "$SERVICE" "$RTIMER" "$RSERVICE"; do
  sed "s|@PROJECT@|$PROJECT|g" "$PROJECT/systemd/$u" > "$UNIT_DIR/$u"
  log "설치: $UNIT_DIR/$u"
done

systemctl --user daemon-reload
systemctl --user enable --now "$TIMER" "$RTIMER" >/dev/null
systemctl --user restart "$TIMER" >/dev/null 2>&1 || true

# ── 검증 ─────────────────────────────────────────────────────────
echo
echo "검증"
systemctl --user is-enabled "$TIMER" 2>/dev/null | sed 's/^/  타이머 enabled: /' || true
systemctl --user is-active  "$TIMER" 2>/dev/null | sed 's/^/  타이머 active : /' || true
systemctl --user list-timers "$TIMER" "$RTIMER" --no-pager 2>/dev/null | sed -n '2,3p' | sed 's/^/  다음 실행: /' || true
[ -x "$WRAPPER_DST" ] || log "스왑 자동 회수를 쓰려면: ./install.sh --with-swap (없으면 경고만 합니다)"

echo
echo "지금 한 번 실제로 돌려봅니다 (기본은 보고만 하려면 config.toml mode=report)"
"$PY" "$PROJECT/sweeper.py" || true

echo
echo "완료. 로그: $PROJECT/logs/"
