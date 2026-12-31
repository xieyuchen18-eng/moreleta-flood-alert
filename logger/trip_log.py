#!/usr/bin/env python3
"""外出行程存档（与住所日志分开，出错不影响住所日志）

地点读自 index.html 的 RT_N3 / RT_R74 / TRIP_ROUTE（住所 → 中龙山各线路的途经点和目的地），写入 logs 分支：
  trip/obs-YYYY-MM.csv  每 10 分钟一行：各地 10 km 内最大卫星雨强、50 km 内最近闪电距离
  trip/fc-YYYY-MM.csv   约每 6 小时一次：各地未来 48 小时逐 3 小时预报（9 个模式 + 集合概率 + 高空要素）
仓库是公开的，因此只存固定地点的天气，不存所选目的地、出发时间和实时位置。

用法：python trip_log.py <index.html 路径> <logs 分支目录>
"""
import csv, io, json, os, re, sys, urllib.parse
from datetime import datetime, timedelta
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from log_weather import ENS_MODELS, MODELS, POOL, SAST, UTC, WMS, fnum, get, km, last_time, latest, tiff_bands, write_rows

FC = ["发布时间(南非)", "地点", "时段起(南非)", "平均雨量mm", "最小mm", "最大mm", "P≥1mm %", "P≥10mm %", "报雷暴模式数", "模式数",
      "最大CAPE", "最低抬升指数", "最大700hPa湿度%", "最低500hPa温度", "500hPa风km/h", "500hPa风向°", "最大阵风km/h", "最低能见度m"]
UA = ["cape", "lifted_index", "relative_humidity_700hPa", "temperature_500hPa", "wind_speed_500hPa", "wind_direction_500hPa", "wind_gusts_10m", "visibility"]
stamp = lambda t: t.astimezone(SAST).strftime("%Y-%m-%d %H:%M")
iso = lambda t: t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def places(index_html):
    s = open(index_html, encoding="utf-8").read()
    s = s[s.index("const RT_N3"):s.index("let rtF")]
    P = {}
    for n, la, lo in re.findall(r'\["([^"]+)", (-?\d+\.\d+), (-?\d+\.\d+), \d+\]', s):
        P.setdefault(n, (float(la), float(lo)))
    if len(P) < 5:
        raise RuntimeError("未能从 index.html 读到途经点")
    return P


def realign(fn, fields):
    """地点增减或换序时，旧行按列名对齐；已停用地点的列保留在最后"""
    if not os.path.exists(fn):
        return
    old = list(csv.reader(open(fn, encoding="utf-8-sig")))
    if not old or old[0] == fields:
        return
    fields += [c for c in old[0] if c not in fields]
    with open(fn, "w", newline="", encoding="utf-8-sig") as fh:
        csv.writer(fh).writerows([fields] + [[dict(zip(old[0], r)).get(c, "") for c in fields] for r in old[1:]])


def obs(P, root):
    la = [p[0] for p in P.values()]; lo = [p[1] for p in P.values()]
    s, n, w, e = min(la) - .5, max(la) + .5, min(lo) - .55, max(lo) + .55
    W, H = int((e - w) / .025), int((n - s) / .025)
    yy, xx = np.mgrid[0:H, 0:W] + .5
    LAT, LON = n - yy / H * (n - s), w + xx / W * (e - w)
    D = {k: km(p[0], p[1], LAT, LON) for k, p in P.items()}
    tR, tL = latest("h40b"), latest("li_afa")
    last = last_time(os.path.join(root, "trip", "obs-*.csv"))
    first = max(tR - timedelta(hours=12), last + timedelta(minutes=10)) if last else tR - timedelta(hours=6)
    ts = []
    t = tR
    while t >= first:
        ts.append(t); t -= timedelta(minutes=10)
    ts.reverse()

    def rain(t):
        try:
            b, ct = get(f"{WMS}/ows?service=WCS&version=1.0.0&request=GetCoverage&coverage=mtg_fd:h40b&crs=EPSG:4326&bbox={w},{s},{e},{n}"
                        f"&width={W}&height={H}&format=GeoTIFF&time={iso(t)}", tries=2, timeout=40)
            return np.nan_to_num(tiff_bands(b)[0]) if "tiff" in ct else None
        except Exception:
            return None

    def light(t):
        if t > tL:
            return None
        try:
            b, ct = get(f"{WMS}/li_afa/ows?service=WMS&version=1.3.0&request=GetMap&layers=li_afa&styles=&crs=EPSG:4326&bbox={s},{w},{n},{e}"
                        f"&width={W}&height={H}&format=image/png&transparent=true&time={iso(t)}", tries=2, timeout=40)
            return np.asarray(Image.open(io.BytesIO(b)).convert("RGBA"))[..., 3] > 0 if "png" in ct else None
        except Exception:
            return None

    R = list(POOL.map(rain, ts)); L0 = list(POOL.map(light, ts)); L1 = list(POOL.map(light, [t - timedelta(minutes=5) for t in ts]))
    fields = ["时间(南非)"] + [f"{k} 雨强mm/h" for k in P] + [f"{k} 最近闪电km" for k in P]
    rows = []
    for t, r, a, b in zip(ts, R, L0, L1):
        if r is None and a is None and b is None:
            continue
        li = None if a is None and b is None else (a if b is None else b if a is None else a | b)
        row = [stamp(t)] + [fnum(max(0., float(r[D[k] <= 10].max()))) if r is not None else "" for k in P]
        for k in P:   # 空白 = 无数据；“>50” = 50 km 内无闪电
            m = None if li is None else li & (D[k] <= 50)
            row.append("" if m is None else f"{D[k][m].min():.0f}" if m.any() else ">50")
        rows.append(row)
    for m in sorted({x[0][:7] for x in rows}):
        realign(os.path.join(root, "trip", f"obs-{m}.csv"), fields)
        write_rows(os.path.join(root, "trip", f"obs-{m}.csv"), fields, [x for x in rows if x[0][:7] == m])
    return len(rows)


def forecast(P, root):
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    last = last_time(os.path.join(root, "trip", "fc-*.csv"))
    if last and now - last < timedelta(hours=5, minutes=30):
        return 0
    base = {"latitude": ",".join(str(p[0]) for p in P.values()), "longitude": ",".join(str(p[1]) for p in P.values()), "timezone": "GMT", "forecast_days": 4}
    q = lambda host, o: json.loads(get(f"https://{host}.open-meteo.com/v1/{'ensemble' if 'ens' in host else 'forecast'}?" + urllib.parse.urlencode({**base, **o}))[0])
    mod = q("api", {"hourly": "precipitation,weather_code", "models": ",".join(m for m, _ in MODELS)})
    ua = q("api", {"hourly": ",".join(UA)})
    try:
        ens = q("ensemble-api", {"hourly": "precipitation", "models": ENS_MODELS})
    except Exception as ex:
        print("行程集合预报失败：", ex); ens = None
    T = lambda j: [datetime.fromisoformat(x).replace(tzinfo=UTC) for x in j["hourly"]["time"]]
    # 时段按南非时间 0、3、6…时对齐
    t0 = now.astimezone(SAST); t0 = t0.replace(hour=t0.hour // 3 * 3)
    rows = []
    for i, k in enumerate(P):
        hm, hu, tm, tu = mod[i]["hourly"], ua[i]["hourly"], T(mod[i]), T(ua[i])
        he, te = (ens[i]["hourly"], T(ens[i])) if ens else ({}, [])
        mem = [v for x, v in he.items() if x.startswith("precipitation") and any(z is not None for z in v)]
        for b in range(16):
            a, z = t0 + timedelta(hours=3 * b), t0 + timedelta(hours=3 * b + 3)
            ii = [j for j, x in enumerate(tm) if a < x <= z]; iu = [j for j, x in enumerate(tu) if a <= x <= z]; ie = [j for j, x in enumerate(te) if a < x <= z]
            sums, th = [], 0
            for m, _ in MODELS:
                p, c = hm.get("precipitation_" + m) or [], hm.get("weather_code_" + m) or []
                v = [p[j] for j in ii if j < len(p) and p[j] is not None]
                if len(v) < len(ii) or not v:
                    continue
                sums.append(sum(v)); th += any(j < len(c) and (c[j] or 0) >= 95 for j in ii)
            if not sums:
                continue
            es = [sum(v[j] or 0 for j in ie) for v in mem] if ie else []
            pr = lambda x: f"{100 * sum(q_ >= x for q_ in es) / len(es):.0f}" if es else ""
            g = lambda n_, f: (lambda v: f(v) if v else None)([hu[n_][j] for j in iu if hu.get(n_) and hu[n_][j] is not None])
            mid = lambda v: v[len(v) // 2]
            rows.append([stamp(now), k, stamp(a), fnum(sum(sums) / len(sums)), fnum(min(sums)), fnum(max(sums)), pr(1), pr(10), str(th), str(len(sums)),
                         fnum(g("cape", max), 0), fnum(g("lifted_index", min)), fnum(g("relative_humidity_700hPa", max), 0), fnum(g("temperature_500hPa", min)),
                         fnum(g("wind_speed_500hPa", mid), 0), fnum(g("wind_direction_500hPa", mid), 0), fnum(g("wind_gusts_10m", max), 0), fnum(g("visibility", min), 0)])
    if rows:
        write_rows(os.path.join(root, "trip", f"fc-{rows[0][0][:7]}.csv"), FC, rows)
    return len(rows)


if __name__ == "__main__":
    P, bad = places(sys.argv[1]), 0
    for name, f in (("实况", obs), ("预报", forecast)):
        try:
            print(f"行程{name} {f(P, sys.argv[2])} 行（{len(P)} 个地点）")
        except Exception as ex:
            bad += 1; print(f"行程{name}失败：", repr(ex))
    sys.exit(1 if bad == 2 else 0)
