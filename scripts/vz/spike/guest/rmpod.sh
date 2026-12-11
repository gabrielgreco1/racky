#!/bin/bash
# rmpod.sh <i>: para o computador i e solta o que era dele (processos, tmpfs, camada de cima, veth).
i=$1; P=/run/pods/c$i; U=$(cat $P/pid); C=$(pgrep -P $U | head -1)
kill -TERM $C 2>/dev/null
for n in $(seq 1 60); do kill -0 $U 2>/dev/null || break; sleep 0.1; done
kill -KILL $C $U 2>/dev/null
sleep 0.3
ip link del vh$i 2>/dev/null
rm -rf $P/upper $P/work
echo "pod c$i stopped"
