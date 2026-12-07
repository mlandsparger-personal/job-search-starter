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
ROOT_DIR="$(pwd)"
PLIST_SRC="$ROOT_DIR/scripts/$LABEL.plist"
PLIST_DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_FILE="$ROOT_DIR/tracker/server.log"
UID_NUM=$(id -u)

cmd="${1:-status}"

case "$cmd" in
  install|start)
    mkdir -p "$HOME/Library/LaunchAgents"
    mkdir -p "$ROOT_DIR/tracker"
    if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
      PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
    else
      PYTHON_BIN="$(command -v python3)"
    fi
    sed -e "s|__REPO_DIR__|$ROOT_DIR|g" -e "s|__PYTHON_BIN__|$PYTHON_BIN|g" -e "s|__HOME__|$HOME|g" "$PLIST_SRC" > "$PLIST_DEST"

    # Stop any manual foreground/daemon process currently holding port 8080
    EXISTING_PID=$(lsof -ti :8080 2>/dev/null || true)
    if [[ -n "$EXISTING_PID" ]]; then
      kill $EXISTING_PID 2>/dev/null || true
      sleep 1
    fi

    launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$UID_NUM" "$PLIST_DEST" 2>/dev/null || launchctl load -w "$PLIST_DEST"
    launchctl kickstart -k "gui/$UID_NUM/$LABEL" 2>/dev/null || true
    sleep 1
    echo "✅ Installed & started macOS LaunchAgent ($LABEL)"
    echo "   Dashboard URL: http://localhost:8080"
    echo "   Log file:      $LOG_FILE"
    lsof -i :8080 || true
    ;;

  restart)
    launchctl kickstart -k "gui/$UID_NUM/$LABEL" 2>/dev/null || {
      "$0" install
    }
    sleep 1
    echo "🔄 Restarted $LABEL"
    lsof -i :8080 || true
    ;;

  stop|uninstall)
    launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || launchctl unload "$PLIST_DEST" 2>/dev/null || true
    EXISTING_PID=$(lsof -ti :8080 2>/dev/null || true)
    if [[ -n "$EXISTING_PID" ]]; then
      kill $EXISTING_PID 2>/dev/null || true
    fi
    echo "🛑 Stopped $LABEL"
    ;;

  status)
    echo "=== macOS LaunchAgent Status ($LABEL) ==="
    if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
      echo "✅ LaunchAgent is LOADED and managed by macOS launchd (auto-starts on login & keeps alive)"
    else
      echo "ℹ️  LaunchAgent is not loaded via launchctl yet (run: ./scripts/service.sh install)"
    fi
    echo ""
    echo "=== Port 8080 Process ==="
    lsof -i :8080 || echo "Not listening on 8080"
    echo ""
    if [[ -f "$LOG_FILE" ]]; then
      echo "=== Recent Auto-Poller & Server Logs ($LOG_FILE) ==="
      tail -n 15 "$LOG_FILE"
    fi
    ;;

  logs)
    touch "$LOG_FILE"
    tail -f "$LOG_FILE"
    ;;

  *)
    echo "Usage: $0 {install|status|restart|stop|logs}"
    exit 1
    ;;
esac
