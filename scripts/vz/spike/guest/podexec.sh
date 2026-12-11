#!/bin/bash
# podexec.sh <i> <user> <cmd>: comando dentro do computador i (todos os namespaces dele), como o usuário dado e sem capacidade.
i=$1; u=$2; shift; shift; U=$(cat /run/pods/c$i/pid); C=$(pgrep -P $U | head -1)
exec nsenter -t $C -n -m -p -u -i -- chroot /run/pods/c$i/root setpriv --reuid=$u --regid=$u --clear-groups --bounding-set=-all --inh-caps=-all --no-new-privs bash -c "cd /work 2>/dev/null; $*"
