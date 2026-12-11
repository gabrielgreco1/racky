# Job de memória gradual: N MB a RATE MB/s (o balão acompanha, nada vai para o swap), segura HOLD s e sai.
import sys, time
n, hold, rate = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3])
blob = []
for i in range(n):
    b = bytearray(1 << 20); b[::4096] = b"x" * 256; blob.append(b)
    if (i + 1) % rate == 0: time.sleep(1)
time.sleep(hold)
print("held", len(blob))
