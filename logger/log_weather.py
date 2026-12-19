#!/usr/bin/env python3
"""小河沟自动气象日志（GitHub Actions 定时运行）

每次运行：从 EUMETSAT 卫星取最近的降水（每 10 分钟一帧）和闪电（每 5 分钟一帧），
按页面同样的方法算出上游汇水区的雨量、周边强降水、闪电距离，
每个 10 分钟时次写一行到 logs/YYYY-MM.csv（南非时间）。上次以后漏掉的时次会自动补上（最多补 3 小时）。

用法：python log_weather.py <index.html 路径> <日志目录>
"""
import csv, io, json, math, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
from PIL import Image

WMS = "https://view.eumetsat.int/geoserver/mtg_fd"
N, LA = 320, 1.05
SAST = timezone(timedelta(hours=2))
PAL = [("ccffcc", 1), ("99e699", 3), ("66cc66", 5.5), ("33b333", 8.5), ("3399cc", 12.5), ("3366ff", 17.5), ("0000ff", 22.5),
       ("6600cc", 27.5), ("9933cc", 35), ("cc0099", 45), ("800080", 60)]
PAL = [(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), v) for h, v in PAL]
FIELDS = ["时间(南非)", "上游平均雨强mm/h", "上游最大雨强mm/h", "上游30分钟雨量mm", "上游1小时雨量mm",
          "30km内最大雨强mm/h", "30km内强降水面积km2", "最近闪电距上游km", "15km内闪电面积km2", "30km内闪电面积km2",
          "观测等级", "前24h雨量mm", "预报未来1h mm", "预报未来6h mm", "预报未来6h最大CAPE"]
LEVEL_NAMES = ["绿", "黄", "橙", "红"]


def get(url, tries=3):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "stream-flood-logger"}), timeout=60) as r:
                return r.read(), r.headers.get("content-type", "")
        except Exception as e:
            if k == tries - 1:
                raise
            time.sleep(5)


def read_config(index_html):
    s = open(index_html, encoding="utf-8").read()
    ring = json.loads(re.search(r"const WS_RING = (\[\[.*?\]\]);", s).group(1))
    d = re.search(r"const DEF = \{(.*?)\};", s, re.S).group(1)
    num = lambda k: float(re.search(rf"\b{k}:\s*(-?[\d.]+)", d).group(1))
    return {"lat": num("lat"), "lon": num("lon"), "clat": num("clat"), "clon": num("clon"), "ring": ring,
            "y30": num("y30"), "o30": num("o30"), "r30": num("r30"), "y": num("y"), "o": num("o"), "r": num("r"),
            "rateY": num("rateY"), "wet24": num("wet24")}


def latest(layer):
    t, _ = get(f"{WMS}/{layer}/ows?service=WMS&request=GetCapabilities&version=1.3.0&_={int(time.time())}")
    m = re.search(rb'name="time"[^>]*default="([^"]+)"', t)
    return datetime.fromisoformat(m.group(1).decode().replace("Z", "+00:00"))


def grid(layer, t, G):
    u = (f"{WMS}/{layer}/ows?service=WMS&version=1.3.0&request=GetMap&layers={layer}&styles=&crs=EPSG:4326"
         f"&bbox={G['s']},{G['w']},{G['n']},{G['e']}&width={N}&height={N}&format=image/png&transparent=true"
         f"&time={t.strftime('%Y-%m-%dT%H:%M:%S.000Z')}")
    try:
        b, ct = get(u)
    except Exception:
        return None
    if "png" not in ct:
        return None
    return Image.open(io.BytesIO(b)).convert("RGBA").load()


_pc = {}
def rgb2rate(r, g, b):
    k = (r, g, b)
    if k not in _pc:
        _pc[k] = min(PAL, key=lambda p: (r - p[0]) ** 2 + (g - p[1]) ** 2 + (b - p[2]) ** 2)[3]
    return _pc[k]


def in_poly(lat, lon, poly):
    c, j = False, len(poly) - 1
    for i in range(len(poly)):
        yi, xi = poly[i]; yj, xj = poly[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            c = not c
        j = i
    return c


def main(index_html, log_dir):
    C = read_config(index_html)
    lo = LA * 111.0 / (111.32 * math.cos(math.radians(C["lat"])))
    G = {"s": C["lat"] - LA, "n": C["lat"] + LA, "w": C["lon"] - lo, "e": C["lon"] + lo}
    kmpp = 2 * LA * 111.0 / N
    px2ll = lambda x, y: (G["n"] - y / N * (G["n"] - G["s"]), G["w"] + x / N * (G["e"] - G["w"]))
    dist = lambda a, b: math.hypot((b[1] - a[1]) * 111.32 * math.cos(math.radians(a[0])), (b[0] - a[0]) * 111.0)

    # 像素预处理：汇水区掩膜、到住所 / 上游中心的距离（只保留 100 km 内的像素）
    catch, pix = [], []
    for y in range(N):
        for x in range(N):
            ll = px2ll(x + .5, y + .5)
            if in_poly(ll[0], ll[1], C["ring"]):
                catch.append((x, y))
            dh, dc = dist((C["lat"], C["lon"]), ll), dist((C["clat"], C["clon"]), ll)
            if dc <= 100 or dh <= 30:
                pix.append((x, y, dh, dc))

    # 已记录到哪个时次
    os.makedirs(log_dir, exist_ok=True)
    last = None
    for f in sorted(os.listdir(log_dir))[-2:]:
        if f.endswith(".csv"):
            rows = list(csv.reader(open(os.path.join(log_dir, f), encoding="utf-8-sig")))
            if len(rows) > 1:
                last = datetime.strptime(rows[-1][0], "%Y-%m-%d %H:%M").replace(tzinfo=SAST)

    tR, tL = latest("h40b"), latest("li_afa")
    first = tR - timedelta(hours=3)
    if last and last + timedelta(minutes=10) > first:
        first = last + timedelta(minutes=10)
    targets = []
    t = tR
    while t >= first:
        targets.append(t); t -= timedelta(minutes=10)
    targets.reverse()
    if not targets:
        print("没有新的时次"); return

    # 降水帧：目标时次 + 之前 50 分钟（算 1 小时雨量）
    rain = {}
    t = targets[0] - timedelta(minutes=50)
    while t <= tR:
        im = grid("h40b", t, G)
        if im is not None:
            fr = {}
            for x, y, dh, dc in pix:
                p = im[x, y]
                if p[3] > 0:
                    fr[(x, y)] = rgb2rate(*p[:3])
            for x, y in catch:
                p = im[x, y]
                if p[3] > 0 and (x, y) not in fr:
                    fr[(x, y)] = rgb2rate(*p[:3])
            rain[t] = fr
        t += timedelta(minutes=10)

    # 闪电帧（每 5 分钟）
    light = {}
    t = targets[0] - timedelta(minutes=5)
    while t <= min(tL, targets[-1]):
        im = grid("li_afa", t, G)
        if im is not None:
            light[t] = {(x, y): (3 if im[x, y][1] < 80 else 2 if im[x, y][1] < 200 else 1)
                        for x, y, dh, dc in pix if im[x, y][3] > 0}
        t += timedelta(minutes=5)

    # 数值预报（Open-Meteo，上游中心）
    om = {}
    try:
        q = (f"https://api.open-meteo.com/v1/forecast?latitude={C['clat']}&longitude={C['clon']}&timezone=Africa%2FJohannesburg"
             f"&hourly=precipitation,cape&past_hours=24&forecast_hours=7")
        h = json.loads(get(q)[0])["hourly"]
        now = datetime.now(SAST)
        ts = [datetime.fromisoformat(s).replace(tzinfo=SAST) for s in h["time"]]
        k = next((i for i, x in enumerate(ts) if x > now), len(ts))
        om = {"past24": sum(v or 0 for v in h["precipitation"][max(0, k - 24):k]),
              "n1": h["precipitation"][k] if k < len(ts) else None,
              "n6": sum(v or 0 for v in h["precipitation"][k:k + 6]),
              "cape": max([v or 0 for v in h["cape"][k:k + 6]] or [0])}
    except Exception as e:
        print("Open-Meteo 失败：", e)

    wet = om.get("past24", 0) >= C["wet24"]
    f = .85 if wet else 1
    area = kmpp * kmpp
    out = []
    for t in targets:
        if t not in rain:
            continue
        fr = rain[t]
        mean = lambda fr: sum(fr.get(p, 0) for p in catch) / max(1, len(catch))
        mx = max([fr.get(p, 0) for p in catch] or [0])
        acc = lambda mins: sum(mean(rain[t - timedelta(minutes=10 * i)]) / 6 for i in range(mins // 10) if (t - timedelta(minutes=10 * i)) in rain)
        o30, o60 = acc(30), acc(60)
        r30max, heavy = 0, 0
        for x, y, dh, dc in pix:
            if dh <= 30:
                v = fr.get((x, y), 0)
                r30max = max(r30max, v)
                if v >= C["rateY"]:
                    heavy += area
        lf = {}
        for tt in (t, t - timedelta(minutes=5)):
            for p, v in light.get(tt, {}).items():
                lf[p] = max(lf.get(p, 0), v)
        ld, l15, l30 = None, 0, 0
        for x, y, dh, dc in pix:
            if (x, y) in lf:
                if ld is None or dc < ld:
                    ld = dc
                if dh <= 15: l15 += area
                if dh <= 30: l30 += area
        lvl = 0
        for i, t30, t60 in ((3, C["r30"], C["r"]), (2, C["o30"], C["o"]), (1, C["y30"], C["y"])):
            if o30 >= t30 * f or o60 >= t60 * f:
                lvl = i; break
        is_last = t == targets[-1]
        r1 = lambda v: "" if v is None else f"{v:.1f}"
        out.append([t.astimezone(SAST).strftime("%Y-%m-%d %H:%M"), r1(mean(fr)), r1(mx), r1(o30), r1(o60),
                    r1(r30max), f"{heavy:.0f}", "" if ld is None or ld > 100 else f"{ld:.0f}", f"{l15:.0f}", f"{l30:.0f}",
                    LEVEL_NAMES[lvl],
                    r1(om.get("past24")) if is_last else "", r1(om.get("n1")) if is_last else "",
                    r1(om.get("n6")) if is_last else "", f"{om['cape']:.0f}" if is_last and "cape" in om else ""])

    for row in out:
        fn = os.path.join(log_dir, row[0][:7] + ".csv")
        new = not os.path.exists(fn)
        with open(fn, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(FIELDS)
            w.writerow(row)
    print(f"写入 {len(out)} 行：{out[0][0] if out else ''} → {out[-1][0] if out else ''}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
