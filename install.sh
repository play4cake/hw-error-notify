#!/bin/bash
# install.sh — установка hw-error-notify на машине, от root (из копии этого репо на машине).
# С рабочей машины на другие: ./deploy.sh <ssh-хост>… install|test|selftest|scan|status|log|uninstall
#
#   install    положить скрипт и службу, включить и запустить службу (следит с текущего момента)
#   test       отправить в Telegram проверочное сообщение (бот и чат)
#   selftest   записать в журнал ядра проверочную строку и убедиться, что служба её отправила
#   scan       показать аппаратные ошибки за текущую загрузку (ничего не отправляет); за 30 дней:
#              /usr/local/sbin/hw-error-notify scan --since -30d
#   status     состояние службы и последние строки её журнала
#   log        журнал службы за 7 дней
#   uninstall  остановить и удалить службу и скрипт; место в журнале (/var/lib/private/hw-error-notify) остаётся
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
BIN=/usr/local/sbin/hw-error-notify
UNIT=/etc/systemd/system/hw-error-notify.service
ENV_FILE=/etc/container-notify.env

die() { echo "ошибка: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "нужен root"

case ${1:-} in
install)
  for c in python3 journalctl systemctl; do command -v "$c" >/dev/null || die "нет программы $c"; done
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "нужен python3 3.8 или новее"
  getent group systemd-journal >/dev/null || die "нет группы systemd-journal — служба не сможет читать журнал"
  # 2026-12-27: LoadCredential= есть только с systemd 247; в старом (Ubuntu 20.04, EL8) служба молча осталась бы
  # без файла бота.
  sdv=$(systemctl --version | awk 'NR==1 {print $2}'); sdv=${sdv%%[!0-9]*}
  [ "${sdv:-0}" -ge 247 ] || die "нужен systemd 247 или новее (LoadCredential), здесь ${sdv:-?}"
  # Без файла бота systemd не запустит службу (LoadCredential) — проверяем заранее.
  [ -f "$ENV_FILE" ] || die "нет $ENV_FILE (TG_BOT_TOKEN, TG_CHAT_ID, HOST_LABEL; 600 root) — сначала положите файл бота"
  [ "$(stat -c %u "$ENV_FILE")" = 0 ] || die "$ENV_FILE должен принадлежать root"
  (( 8#$(stat -c %a "$ENV_FILE") & 8#022 )) && die "$ENV_FILE могут менять группа или другие — нужно chmod 600"
  install -m 755 "$HERE/hw-error-notify" "$BIN"
  # 1.1.0 (2026-12-28): ключ клиента визора telegram-visord-notify отдаётся службе, если он есть. Запасное значение
  # SetCredential=visord.env:# (1.1.1: пустое systemd в юните отбрасывает) проверено на systemd 255, 257 и 259; на более старых (< 250)
  # строки визора не ставим — там служба без файла визора могла бы не запуститься.
  if [ "${sdv:-0}" -ge 250 ]; then
    install -m 644 "$HERE/hw-error-notify.service" "$UNIT"
  else
    grep -v 'visord.env' "$HERE/hw-error-notify.service" > "$UNIT"; chmod 644 "$UNIT"
    echo "systemd ${sdv}: без визора telegram-visord-notify (нужен systemd 250+), Telegram — напрямую"
  fi
  [ -s /etc/telegram-visord.env ] && echo "визор: есть /etc/telegram-visord.env — сообщения пойдут через него"
  systemctl daemon-reload
  systemctl enable hw-error-notify.service
  started=$(date '+%Y-%m-%d %H:%M:%S')
  systemctl restart hw-error-notify.service
  sleep 2
  systemctl is-active --quiet hw-error-notify.service || { journalctl -u hw-error-notify -n 20 --no-pager; die "служба не запустилась"; }
  if grep -q 'Telegram НЕ настроен' <<<"$(journalctl -u hw-error-notify --since "$started" -q --no-pager -o cat)"; then
    journalctl -u hw-error-notify --since "$started" -q --no-pager -o cat | tail -5
    die "служба работает, но не видит бота в $ENV_FILE — проверьте TG_BOT_TOKEN и TG_CHAT_ID"
  fi
  echo "установлено: $BIN, $UNIT; служба работает ($("$BIN" version))"
  ;;
test) "$BIN" test ;;
selftest)
  since=$(date '+%Y-%m-%d %H:%M:%S')
  "$BIN" selftest
  for _ in $(seq 1 30); do
    sleep 1
    if grep -q '^событие selftest.*Telegram: отправлено' <<<"$(journalctl -u hw-error-notify --since "$since" -q --no-pager -o cat)"; then
      echo "самопроверка пройдена: служба увидела строку в журнале и отправила её в Telegram"; exit 0
    fi
  done
  journalctl -u hw-error-notify --since "$since" -q --no-pager -o cat | tail -5
  die "служба не отправила проверочную строку за 30 с (если «в очереди» — нет связи с Telegram, уйдёт позже)"
  ;;
scan) "$BIN" scan -b ;;
status) systemctl status hw-error-notify.service --no-pager -n 15 || true ;;
log) journalctl -u hw-error-notify --since -7d --no-pager -q | tail -n 60 ;;
uninstall)
  systemctl disable --now hw-error-notify.service 2>/dev/null || true
  rm -f "$BIN" "$UNIT"
  systemctl daemon-reload
  systemctl reset-failed hw-error-notify.service 2>/dev/null || true
  echo "удалено; место в журнале /var/lib/private/hw-error-notify оставлено"
  ;;
*)
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
  ;;
esac
