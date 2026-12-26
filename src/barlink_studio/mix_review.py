"""Independent lossless reconciliation. No renderer, planner or mixer calls."""
from .cut_contract import number, pack, require, sha, unpack


def reconcile(trusted, body, expected, voice, fx, music, bed, result):
    require(unpack(trusted) == dict(kind="opening.1", size=len(body), digest=sha(body),
                                    production=False), "receipt")
    p = unpack(body)
    n = number(expected["samples"], 1, 2880000)
    require(pack(expected) == pack(p["bound"]) and p["production"] is False
            and p["schema"] == "opening.1" and p["rate"] == 48000 and p["step"] == 480
            and p["unit"] == 1000000 and p["voice"] == [1, 1] and p["effects"] == [2, 5])
    require(p["stems"] == list(map(sha, (voice, fx, music))), "source")
    end = min(n, 192000) if music else 0
    require(p["stop"] == end and len(music) == end*2
            and all(type(x) is bytes and len(x) == n*2 for x in (voice, fx, bed, result)), "length")
    seen = set()
    last = 0
    for event in expected["events"]:
        a, b = event["sample"], event["stop"]
        require(event["id"] not in seen and last <= a < b <= n and a % 1600 == 0
                and not any(fx[last*2:a*2]) and any(fx[a*2:b*2]), "event")
        seen.add(event["id"])
        last = b
    require(not any(fx[last*2:]), "extra")
    g = p["gains"]
    require(not any(bed[end*2:]), "spill")
    if end:
        require(len(g) == (end+479)//480+1 and g[0] == g[-1] == 0
                and all(type(k) is int and 0 <= k <= 850000 for k in g)
                and any(bed[:96000]) and not any(bed[end*2-2:end*2]), "envelope")
    else:
        require(g == [])
    v, e, m, y, z = (memoryview(x).cast("h") for x in (voice, fx, music, bed, result))
    for i in range(n):
        if i < end:
            q = i//480
            numerator = g[q]*480+(g[q+1]-g[q])*(i % 480)
            require((m[i]*numerator+240000000)//480000000 == y[i], "gain")
        require(abs(z[i]) < 32767 and z[i]-y[i]-round(e[i]*0.4) == v[i], "narration")
    return dict(samples=n, frames=(n+1599)//1600, audio=sha(result), plan=sha(body),
                voice=sha(voice), production=False)
