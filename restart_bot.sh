#!/usr/bin/env bash
# 在 VM 上一次完成：拉最新程式 → （需要時）安裝套件 → 檢查語法 → 重啟機器人 → 顯示狀態與 log
#
# 用法（在專案資料夾裡）：
#   ./restart_bot.sh        # 更新並重啟
#   ./restart_bot.sh -f     # 更新並重啟，之後持續看 log（Ctrl+C 離開，不會停掉機器人）
#
# 需要：你的帳號能用 sudo（重啟 systemd 服務要用）。
# 專案資料夾屬於 placesbot 等其他使用者時，git / pip 會自動用那個使用者執行。
set -euo pipefail

SERVICE="places-bot"
FOLLOW=0
[[ "${1:-}" == "-f" ]] && FOLLOW=1

cd "$(dirname "$(readlink -f "$0")")"
OWNER="$(stat -c %U .)"

# 用專案擁有者的身分執行（避免 root 或別人建出檔案，之後 git pull 權限出錯）
as_owner() {
    if [[ "$(id -un)" == "$OWNER" ]]; then
        "$@"
    else
        sudo -u "$OWNER" -H "$@"
    fi
}

step() { printf '\n\033[1;36m▶ %s\033[0m\n' "$*"; }
fail() { printf '\n\033[1;31m✖ %s\033[0m\n' "$*" >&2; exit 1; }

step "檢查本機修改"
# .env 等機密檔已在 .gitignore，不會出現在這裡；有其他修改代表有人在 VM 上直接改程式。
# 忽略檔案權限的變動（例如有人 chmod +x），那不算改程式
if [[ -n "$(as_owner git -c core.fileMode=false status --porcelain --untracked-files=no)" ]]; then
    as_owner git -c core.fileMode=false status --short --untracked-files=no
    fail "VM 上有未 commit 的修改，git pull 可能會衝突。請先處理（git stash 或 git checkout -- <檔案>）再執行。"
fi

step "拉最新程式（git pull）"
OLD="$(as_owner git rev-parse HEAD)"
as_owner git -c core.fileMode=false pull --ff-only || fail "git pull 失敗。若顯示分支分歧，請確認 VM 上沒有自己的 commit。"
NEW="$(as_owner git rev-parse HEAD)"

if [[ "$OLD" == "$NEW" ]]; then
    echo "已經是最新版本（$(as_owner git log -1 --format='%h %s')），照樣重啟。"
else
    echo "更新了這些 commit："
    as_owner git log --oneline "$OLD..$NEW"
fi
CHANGED="$(as_owner git diff --name-only "$OLD" "$NEW")"

if [[ ! -x .venv/bin/python ]]; then
    step "建立虛擬環境（.venv）"
    as_owner python3 -m venv .venv
    CHANGED="requirements.txt"$'\n'"$CHANGED"
fi

if grep -qx "requirements.txt" <<<"$CHANGED"; then
    step "requirements.txt 有變，安裝套件"
    as_owner .venv/bin/pip install -q -r requirements.txt
fi

step "檢查語法"
as_owner .venv/bin/python -m compileall -q bot.py config.py models.py cogs services \
    || fail "程式有語法錯誤，沒有重啟（機器人還在跑舊版本）。"

if grep -qx "deploy/places-bot.service" <<<"$CHANGED"; then
    step "systemd 設定有變，更新服務設定"
    sudo cp deploy/places-bot.service "/etc/systemd/system/$SERVICE.service"
    sudo systemctl daemon-reload
fi

step "重啟 $SERVICE"
sudo systemctl restart "$SERVICE"
sleep 5

if sudo systemctl is-active --quiet "$SERVICE"; then
    printf '\n\033[1;32m✔ 機器人運作中（%s）\033[0m\n' "$(as_owner git log -1 --format='%h %s')"
else
    sudo journalctl -u "$SERVICE" -n 30 --no-pager
    fail "機器人沒有正常啟動，請看上面的 log。"
fi

step "最近的 log"
sudo journalctl -u "$SERVICE" -n 15 --no-pager

if (( FOLLOW )); then
    step "持續顯示 log（Ctrl+C 離開，機器人會繼續跑）"
    sudo journalctl -u "$SERVICE" -f
fi
