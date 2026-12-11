# Job de memória com dados que não comprimem: N MB de bytes aleatórios a RATE MB/s, segura HOLD s e sai.
# (O memjob.py do time deixa páginas quase todas zeradas, que um arquivo de estado comprimido guardaria de graça.)
import os, sys, time
n, hold, rate = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3])
blob = []
for i in range(n):
    blob.append(bytearray(os.urandom(1 << 20)))
    if (i + 1) % rate == 0: time.sleep(1)
time.sleep(hold)
print("held", len(blob), "random")
