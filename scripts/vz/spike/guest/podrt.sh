#!/bin/bash
# podrt.sh <i> <METHOD> <path> [json]: chamada à admin API do computador i, de dentro da rede e da raiz dele, como `egress`.
i=$1; shift; U=$(cat /run/pods/c$i/pid)
exec nsenter -t $U -n -m -- chroot /run/pods/c$i/root setpriv --reuid=10003 --regid=10003 --clear-groups python3 /opt/dbgtools/rt.py "$@"
