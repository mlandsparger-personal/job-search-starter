#!/usr/bin/env zsh
# ==============================================================================
# macOS Persistent Background Service Manager for Job Search Command Center
# Keeps http://localhost:8080 + 10-Minute Gmail Auto-Poller + Slack Alerts
# running automatically across terminal closes, sleep/wake, and Mac reboots.
#
# Usage:
#   ./scripts/service.sh install    # Install & start permanent macOS LaunchAgent
#   ./scripts/service.sh status     # Check service & port 8080 status + recent logs
#   ./scripts/service.sh restart    # Restart the background service
#   ./scripts/service.sh stop       # Stop / unload the background service
#   ./scripts/service.sh logs       # Follow live server & Gmail auto-poller logs
# ==============================================================================

set -e

LABEL="com.jobsearch.commandcenter"
BUG_LABEL="com.jobsearch.commandcenter.bugreview"
ROOT_DIR="$(pwd)"
PLIST_SRC="$ROOT_DIR/scripts/$LABEL.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
BUG_PLIST_SRC="$ROOT_DIR/scripts/$BUG_LABEL.plist"
BUG_PLIST_DEST="$HOME/Library/LaunchAgents/$BUG_LABEL.plist"
LOG_FILE="$ROOT_DIR/tracker/server.log"
BUG_LOG_FILE="$ROOT_DIR/tracker/bug_review.log"
UID_NUM=$(id -u)

_resolve_python_bin() {
  if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
    echo "$ROOT_DIR/.venv/bin/python"
  else
    command -v python3
  fi
}

_render_plist() {
  local src="$1"
  local dest="$2"
  local pybin="$3"
  sed -e "s|__REPO_DIR__|$ROOT_DIR|g" -e "s|__PYTHON_BIN__|$pybin|g" -e "s|__HOME__|$HOME|g" "$src" > "$dest"
}

cmd="${1:-status}"

case "$cmd" in
  install|start)
    mkdir -p "$HOME/Library/LaunchAgents"
    mkdir -p "$ROOT_DIR/tracker"
    PYTHON_BIN="$(_resolve_python_bin)"
    _render_plist "$PLIST_SRC" "$PLIST_DEST" "$PYTHON_BIN"

    # Stop any manual foreground/daemon process currently holding port 8080
    EXISTING_PID=$(lsof -ti :8080 2>/dev/null || true)
    if [[ -n "$EXISTING_PID" ]]; then
      kill $EXISTING_PID 2>/dev/null || true
      sleep 1
    fi

    launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$UID_NUM" "$PLIST_DEST" 2>/dev/null || launchctl load -w "$PLIST_DEST"
    launchctl kickstart -k "gui/$UID_NUM/$LABEL" 2>/dev/null || true

    if [[ -f "$BUG_PLIST_SRC" ]]; then
      _render_plist "$BUG_PLIST_SRC" "$BUG_PLIST_DEST" "$PYTHON_BIN"
      launchctl bootout "gui/$UID_NUM/$BUG_LABEL" 2>/dev/null || true
      launchctl bootstrap "gui/$UID_NUM" "$BUG_PLIST_DEST" 2>/dev/null || launchctl load -w "$BUG_PLIST_DEST"
    fi
    sleep 1
    echo "✅ Installed & started macOS LaunchAgents ($LABEL + $BUG_LABEL @ 08:15 & 18:15)"
    echo "   Dashboard URL:  http://localhost:8080"
    echo "   Server Log:     $LOG_FILE"
    echo "   Bug Review Log: $BUG_LOG_FILE"
    lsof -i :8080 || true
    ;;

  restart)
    mkdir -p "$HOME/Library/LaunchAgents" "$ROOT_DIR/tracker"
    PYTHON_BIN="$(_resolve_python_bin)"
    launchctl kickstart -k "gui/$UID_NUM/$LABEL" 2>/dev/null || {
      "$0" install
      exit 0
    }
    if [[ -f "$BUG_PLIST_SRC" ]]; then
      _render_plist "$BUG_PLIST_SRC" "$BUG_PLIST_DEST" "$PYTHON_BIN"
      launchctl bootout "gui/$UID_NUM/$BUG_LABEL" 2>/dev/null || true
      launchctl bootstrap "gui/$UID_NUM" "$BUG_PLIST_DEST" 2>/dev/null || launchctl load -w "$BUG_PLIST_DEST"
    fi
    sleep 1
    echo "🔄 Restarted $LABEL (and reloaded $BUG_LABEL timer)"
    lsof -i :8080 || true
    ;;

  stop|uninstall)
    launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || launchctl unload "$PLIST_DEST" 2>/dev/null || true
    launchctl bootout "gui/$UID_NUM/$BUG_LABEL" 2>/dev/null || launchctl unload "$BUG_PLIST_DEST" 2>/dev/null || true
    EXISTING_PID=$(lsof -ti :8080 2>/dev/null || true)
    if [[ -n "$EXISTING_PID" ]]; then
      kill $EXISTING_PID 2>/dev/null || true
    fi
    echo "🛑 Stopped $LABEL and $BUG_LABEL"
    ;;

  bug-review)
    if launchctl print "gui/$UID_NUM/$BUG_LABEL" >/dev/null 2>&1; then
      launchctl kickstart -k "gui/$UID_NUM/$BUG_LABEL"
      echo "🐞 Triggered scheduled bug review via launchd ($BUG_LABEL) -> $BUG_LOG_FILE"
    else
      PYTHON_BIN="$(_resolve_python_bin)"
      "$PYTHON_BIN" -u "$ROOT_DIR/scripts/log_auditor.py" --deep-review
    fi
    ;;

  status)
    echo "=== macOS LaunchAgent Status ($LABEL) ==="
    if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
      echo "✅ LaunchAgent is LOADED and managed by macOS launchd (auto-starts on login & keeps alive)"
    else
      echo "ℹ️  LaunchAgent is not loaded via launchctl yet (run: ./scripts/service.sh install)"
    fi
    if launchctl print "gui/$UID_NUM/$BUG_LABEL" >/dev/null 2>&1; then
      echo "✅ Bug-Review Timer ($BUG_LABEL) is LOADED (runs at 08:15 & 18:15 daily)"
    else
      echo "ℹ️  Bug-Review Timer ($BUG_LABEL) is not loaded yet (run: ./scripts/service.sh install)"
    fi
    echo ""
    echo "=== Port 8080 Process ==="
    lsof -i :8080 || echo "Not listening on 8080"
    echo ""
    if [[ -f "$LOG_FILE" ]]; then
      echo "=== Recent Auto-Poller & Server Logs ($LOG_FILE) ==="
      tail -n 15 "$LOG_FILE"
    fi
    if [[ -f "$BUG_LOG_FILE" ]]; then
      echo ""
      echo "=== Recent Launchd Bug-Review Timer Logs ($BUG_LOG_FILE) ==="
      tail -n 10 "$BUG_LOG_FILE"
    fi
    ;;

  logs)
    touch "$LOG_FILE"
    tail -f "$LOG_FILE"
    ;;

  *)
    echo "Usage: $0 {install|status|restart|stop|bug-review|logs}"
    exit 1
    ;;
esac
