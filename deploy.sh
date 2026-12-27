#!/bin/bash
# deploy.sh — с рабочей машины: скопировать репо на машины в /root/hw-error-notify и выполнить там install.sh <команда>.
#   ./deploy.sh <ssh-хост>… <install|test|selftest|scan|status|log|uninstall>
#   пример: ./deploy.sh root@pc1 root@pc2 install
# ssh-хосты — как для ssh (root@адрес или алиас из ~/.ssh/config), вход — root по ключу (BatchMode).
# На своей машине — без ssh: sudo ./install.sh <команда> (из этой папки).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
[ $# -ge 2 ] || { sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
CMD=${*: -1}; HOSTS=("${@:1:$#-1}")
case $CMD in install|test|selftest|scan|status|log|uninstall) ;; *) echo "неизвестная команда: $CMD" >&2; exit 2 ;; esac

# uninstall убирает и копию репо в /root (остальные команды её оставляют — оттуда запускается install.sh)
POST=; [ "$CMD" = uninstall ] && POST='; rm -rf /root/hw-error-notify'

rc=0
for h in "${HOSTS[@]}"; do
  echo "##### $h: $CMD"
  # только рабочие файлы, без .git и тестов
  if tar -C "$HERE" -cf - hw-error-notify hw-error-notify.service install.sh |
     ssh -o BatchMode=yes -o ConnectTimeout=10 -- "$h" \
       "set -e; rm -rf /root/hw-error-notify; install -d -m 700 /root/hw-error-notify; tar -C /root/hw-error-notify -xf - --no-same-owner; bash /root/hw-error-notify/install.sh $CMD$POST"; then
    :
  else
    echo "!!! $h: ошибка (код $?)"; rc=1
  fi
done
exit $rc
