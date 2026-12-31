#!/usr/bin/env python3
"""雷暴期间的实时雷达分析（GitHub Actions，按需启动）

网页在雷暴模式下写入 obs/radar_request.json → 触发本脚本。脚本每 3 分钟读取一次 NWU Lekwena 雷达原始帧，
计算上游汇水区的雷达雨量、最大回波和逼近的风暴，写入 logs 分支的 radar_now.json，网页读取后并入预警判断。
默认运行 60 分钟；周边 80 km 内连续 20 分钟没有 ≥30 dBZ 回波，或雷达停止更新，则提前结束。

用法：python radar_live.py <index.html> <logs 分支目录> [分钟数]
"""
import io, json, math, os, subprocess, sys, time
from datetime import datetime, timedelta, timezone
import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
from log_weather import read_config, in_poly, km, merc_y, dbz_rate, get, LEK, SAST, DIRS

STEP = 180


def setup(C, man):
    (s, w), (n, e) = man["bounds"]
    W, H = man["size"]
    xs = (np.arange(W) + .5) / W * (e - w) + w
    lats = np.degrees(2 * np.arctan(np.exp(merc_y(n) - (np.arange(H) + .5) / H * (merc_y(n) - merc_y(s)))) - np.pi / 2)
    dlat, dlon = 85 / 111.0, 85 / (111.32 * math.cos(math.radians(C["clat"])))
    yi = np.flatnonzero(np.abs(lats - C["clat"]) <= dlat); xi = np.flatnonzero(np.abs(xs - C["clon"]) <= dlon)
    LON, LAT = np.meshgrid(xs[xi], lats[yi])
    dc = km(C["clat"], C["clon"], LAT, LON)
    mask = in_poly(LAT, LON, C["ring"])
    if not mask.any():
        mask = dc == dc.min()
    # 汇水区边缘外扩 5 km 的环（雷达和卫星都有位置误差）
    near = np.zeros_like(mask)
    for (la, lo) in C["ring"][::3]:
        near |= km(la, lo, LAT, LON) <= 5
    return {"yi": yi, "xi": xi, "LAT": LAT, "LON": LON, "dc": dc, "mask": mask, "ring": near | mask}


def frame_dbz(f, g):
    a = np.asarray(Image.open(io.BytesIO(get(LEK + f["c"], timeout=30)[0])).convert("LA"))
    a = a[g["yi"][0]:g["yi"][-1] + 1, g["xi"][0]:g["xi"][-1] + 1]
    return np.where((a[..., 0] > 0) & (a[..., 1] > 0), a[..., 0].astype(float) - 33.0, np.nan)


def storms(C, f, dt_min):
    """风暴单体：距上游中心的距离、方位，以及按航迹外推是否、何时进入汇水区"""
    try:
        sj = json.loads(get(LEK + f["s"], timeout=30)[0])
    except Exception:
        return []
    out = []
    kx = 111.32 * math.cos(math.radians(C["clat"]))
    for s in sj.get("storms", []):
        try:
            la, lo, dbz = float(s["lat"]), float(s["lon"]), float(s["dbz"])
        except Exception:
            continue
        x, y = (lo - C["clon"]) * kx, (la - C["clat"]) * 111.0          # 相对上游中心，km（东、北为正）
        d = math.hypot(x, y)
        if d > 80:
            continue
        trk = s.get("trk") or []
        vx = vy = None
        if len(trk) >= 3 and dt_min:
            (a0, o0), (a1, o1) = trk[0], trk[-1]
            hrs = (len(trk) - 1) * dt_min / 60
            vx, vy = (o1 - o0) * kx / hrs, (a1 - a0) * 111.0 / hrs
        spd = math.hypot(vx, vy) if vx is not None else None
        r_eq = math.sqrt(max(float(s.get("area") or 0), 1) / math.pi)
        reach = 3.0 + r_eq                                               # 上游汇水区约 3 km 半径 + 风暴等效半径
        eta = None
        if d <= reach:
            eta = 0
        elif spd and 5 <= spd <= 100:
            along = -(x * vx + y * vy) / spd                             # 朝上游中心方向的速度分量对应的距离
            miss = abs(x * vy - y * vx) / spd                            # 最近距离
            if along > 0 and miss <= reach:
                eta = round(max(0, (along - math.sqrt(max(reach ** 2 - miss ** 2, 0)))) / spd * 60)
        b = math.degrees(math.atan2(x, y)) % 360
        out.append({"dbz": round(dbz, 1), "area": s.get("area"), "dist": round(d, 1), "dir": DIRS[int(((b + 22.5) % 360) // 45)],
                    "spd": round(spd) if spd else None, "eta": eta, "n": s.get("n")})
    out.sort(key=lambda s: (s["eta"] is None, s["eta"] if s["eta"] is not None else s["dist"]))
    return out[:6]


RADAR_FIELDS = ["雷达时次(南非)", "上游雨强mm/h", "上游最大dBZ", "上游30分钟雨量mm", "上游1小时雨量mm", "上游及5km内30分钟最大dBZ", "30km内最大dBZ", "80km内最大dBZ", "逼近单体（dBZ/方位/距离km/进入上游分钟）"]


def archive(root, o):
    """雷达分析历史：每个雷达时次一行，写入 radar/YYYY-MM.csv"""
    if o.get("status") not in ("ok", "ended", "quiet") or "frame" not in o:
        return
    import csv
    fn = os.path.join(root, "radar", o["frame"][:7] + ".csv")
    os.makedirs(os.path.dirname(fn), exist_ok=True)
    rows = list(csv.reader(open(fn, encoding="utf-8-sig"))) if os.path.exists(fn) else [RADAR_FIELDS]
    if any(r and r[0] == o["frame"] for r in rows[1:]):
        return
    f = lambda v, d=1: "" if v is None else f"{v:.{d}f}"
    st = "；".join(f"{x['dbz']:.0f}/{x['dir']}/{x['dist']:.0f}/{'' if x['eta'] is None else x['eta']}" for x in o.get("storms", []))
    rows.append([o["frame"], f(o.get("rate")), f(o.get("max_dbz"), 0), f(o.get("r30")), f(o.get("r60")), f(o.get("ring_max30"), 0),
                 f(o.get("near30_dbz"), 0), f(o.get("near80_dbz"), 0), st])
    with open(fn, "w", newline="", encoding="utf-8-sig") as fh:
        csv.writer(fh).writerows(rows)


def push(root, msg):
    subprocess.run(["git", "add", "radar_now.json", "radar"], cwd=root, check=False)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=root).returncode == 0:
        return
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=root, check=False)
    for _ in range(3):
        if subprocess.run(["git", "push", "-q", "origin", "HEAD:logs"], cwd=root).returncode == 0:
            return
        subprocess.run(["git", "pull", "-q", "--rebase", "origin", "logs"], cwd=root)


def main(index_html, root, minutes=60):
    C = read_config(index_html)
    end, quiet_since, g, cache = time.time() + minutes * 60, None, None, {}
    while True:
        now = datetime.now(SAST)
        out = {"written": now.strftime("%Y-%m-%d %H:%M:%S"), "until": datetime.fromtimestamp(end, SAST).strftime("%H:%M"), "status": "ok"}
        stop = False
        try:
            man = json.loads(get(LEK + f"frames.json?_={int(time.time())}", timeout=30)[0])
            fr = man["frames"]
            tl = datetime.fromisoformat(fr[-1]["t"].replace("Z", "+00:00"))
            out["frame"] = tl.astimezone(SAST).strftime("%Y-%m-%d %H:%M")
            age = (datetime.now(timezone.utc) - tl).total_seconds() / 60
            if age > 20:
                out["status"] = "stale"; stop = True
            else:
                g = g or setup(C, man)
                recent = [f for f in fr if datetime.fromisoformat(f["t"].replace("Z", "+00:00")) > tl - timedelta(minutes=62)]
                dts = [(datetime.fromisoformat(b["t"].replace("Z", "+00:00")) - datetime.fromisoformat(a["t"].replace("Z", "+00:00"))).total_seconds() / 60
                       for a, b in zip(recent, recent[1:])]
                dt = float(np.median(dts)) if dts else 2.6
                rows = []
                for f in recent:
                    if f["t"] not in cache:
                        try:
                            z = frame_dbz(f, g)
                            cache[f["t"]] = {"rate": float(dbz_rate(z[g["mask"]]).mean()),
                                             "max": float(np.nanmax(z[g["mask"]])) if not np.all(np.isnan(z[g["mask"]])) else None,
                                             "ring": float(np.nanmax(z[g["ring"]])) if not np.all(np.isnan(z[g["ring"]])) else None,
                                             "near30": float(np.nanmax(np.where(g["dc"] <= 30, z, np.nan))) if np.any((g["dc"] <= 30) & ~np.isnan(z)) else None,
                                             "near80": float(np.nanmax(z)) if not np.all(np.isnan(z)) else None}
                        except Exception:
                            continue
                    rows.append((datetime.fromisoformat(f["t"].replace("Z", "+00:00")), cache[f["t"]]))
                for k in list(cache):
                    if k not in {f["t"] for f in recent}:
                        cache.pop(k)
                acc = lambda mins: (lambda rr: round(float(np.mean([r["rate"] for _, r in rr])) * mins / 60, 1) if len(rr) >= mins / dt * .6 else None)(
                    [x for x in rows if x[0] > tl - timedelta(minutes=mins)])
                last = rows[-1][1] if rows else {}
                ring30 = [r["ring"] for t, r in rows if t > tl - timedelta(minutes=30) and r["ring"] is not None]
                out.update({"dt": round(dt, 1), "rate": round(last.get("rate", 0), 1), "max_dbz": last.get("max"),
                            "r30": acc(30), "r60": acc(60), "ring_max30": max(ring30) if ring30 else None,
                            "near30_dbz": last.get("near30"), "near80_dbz": last.get("near80"),
                            "storms": storms(C, fr[-1], dt)})
                active = (last.get("near80") or 0) >= 30
                quiet_since = None if active else (quiet_since or time.time())
                if quiet_since and time.time() - quiet_since > 20 * 60:
                    out["status"] = "quiet"; stop = True
        except Exception as ex:
            out["status"] = "error"; out["error"] = str(ex)[:120]
        if time.time() + STEP > end:
            stop = True
        if stop and out["status"] == "ok":
            out["status"] = "ended"
        json.dump(out, open(os.path.join(root, "radar_now.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        archive(root, out)
        push(root, f"radar {out.get('frame', '')} {out['status']}")
        print(json.dumps({k: v for k, v in out.items() if k != "storms"}, ensure_ascii=False), len(out.get("storms", [])), "storms")
        if stop:
            return
        time.sleep(STEP)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 60)
