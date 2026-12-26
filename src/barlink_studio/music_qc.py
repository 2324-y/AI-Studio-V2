"""Independent PCM16 verifier. Never use a duration from a container as a voice clock."""
import array
import hashlib
import math
import sys
import wave


def inspect_bed(path, spec):
    count = 48000*spec["requested"]
    usable = (spec["samples"]*48000 + spec["rate"]-1)//spec["rate"]
    if not 0 < usable <= count <= 2880000 or path.stat().st_size != 44 + 4*count:
        raise ValueError("extent")
    with wave.open(str(path), "rb") as w:
        if w.getparams()[:5] != (2, 2, 48000, count, "NONE"):
            raise ValueError("format")
        data = w.readframes(count)
        if len(data) != count*4 or w.readframes(1):
            raise ValueError("truncated")
    raw = array.array("h", data)
    if sys.byteorder != "little":
        raw.byteswap()
    metrics = []
    for c in range(2):
        v = raw[c:2*usable:2]
        def rms(x):
            return math.sqrt(sum(i*i for i in x)/len(x))/32768
        quiet = gap = 0
        for idx in range(0, usable, 4800):
            block = v[idx:idx+4800]
            quiet = quiet + len(block) if rms(block) < .001 else 0
            gap = max(quiet, gap)
        metrics.append(dict(peak=max(map(abs, v))/32768, rms=rms(v),
                            clipped=v.count(-32768)+v.count(32767), dc=sum(v)/usable/32768,
                            jump=max((abs(a-b) for a, b in zip(v, v[1:])), default=0)/32768,
                            tail=rms(v[-24000:]), last=v[-1]/32768, quiet_samples=gap))
    passed = all(m["rms"] >= .002 and m["peak"] < .999 and not m["clipped"] and abs(m["dc"]) < .04
                 and m["jump"] < .8 and m["quiet_samples"] < min(usable, 96000)
                 and m["tail"] >= .0001 for m in metrics)
    with path.open("rb") as stream:
        return dict(passed=passed, metrics=metrics, format="WAV_PCM16_LE", rate=48000, channels=2,
                    bytes=path.stat().st_size, samples=count, usable=usable, start=0, finite=True,
                    sha256=hashlib.file_digest(stream, "sha256").hexdigest(),
                    pcm=hashlib.sha256(data).hexdigest())
