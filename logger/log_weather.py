#!/usr/bin/env python3
"""小河沟自动气象日志（GitHub Actions 每 30 分钟运行）

写两种日志（南非时间，Excel 可直接打开）：
  logs/YYYY-MM.csv  每 10 分钟一行的实况：卫星降水、闪电、NWU Lekwena 雷达、SAWS 预警、土壤湿度、数值预报
  fc/YYYY-MM.csv    每小时一次，6 个全球模式 + 集合预报对未来 0–24 小时上游雨量的预报（用来事后检验、自我校正）
上次以后漏掉的时次会自动补上（卫星最多补 12 小时；雷达只有最近约 1 小时的帧）。

用法：python log_weather.py <index.html 路径> <logs 分支目录>
"""
import csv, io, json, math, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
import numpy as np
from concurrent.futures import ThreadPoolExecutor
POOL = ThreadPoolExecutor(8)   # 并行请求，缩短每次运行时间
from PIL import Image

WMS = "https://view.eumetsat.int/geoserver/mtg_fd"
LEK = "https://data.lekwenaradar.co.za/10/live05/"
SAWS = "https://www.weathersa.co.za/api/WarningAlerts"
N, LA = 320, 1.05
SAST = timezone(timedelta(hours=2))
UTC = timezone.utc
PAL = [("ccffcc", 1), ("99e699", 3), ("66cc66", 5.5), ("33b333", 8.5), ("3399cc", 12.5), ("3366ff", 17.5), ("0000ff", 22.5),
       ("6600cc", 27.5), ("9933cc", 35), ("cc0099", 45), ("800080", 60)]
PAL_RGB = np.array([[int(h[i:i + 2], 16) for i in (0, 2, 4)] for h, _ in PAL], float)
PAL_V = np.array([v for _, v in PAL], float)
MODELS = [("ecmwf_ifs", "ECMWF"), ("ecmwf_aifs025_single", "ECMWF AI"), ("gfs_seamless", "GFS"), ("icon_seamless", "ICON"),
          ("ukmo_seamless", "UKMO"), ("meteofrance_seamless", "法国"), ("gem_seamless", "GEM"), ("jma_seamless", "日本"),
          ("cma_grapes_global", "中国")]
ENS_MODELS = "ecmwf_ifs025,ecmwf_aifs025,gfs025,icon_seamless,gem_global,ukmo_global_ensemble_20km"
FIELDS = ["时间(南非)", "上游平均雨强mm/h", "上游最大雨强mm/h", "上游30分钟雨量mm", "上游1小时雨量mm",
          "30km内最大雨强mm/h", "30km内强降水面积km2", "最近闪电距上游km", "15km内闪电面积km2", "30km内闪电面积km2",
          "观测等级", "前24h雨量mm", "预报未来1h mm", "预报未来6h mm", "预报未来6h最大CAPE",
          # 第二版新增
          "雷达上游平均雨强mm/h", "雷达上游最大dBZ", "雷达上游30分钟雨量mm", "雷达最近强回波(≥40dBZ)距上游km", "雷达帧数",
          "最近闪电方位", "土壤湿度0-9cm", "SAWS预警",
          # 第三版新增：卫星原始数值（WCS）计算的上游雨量
          "原始值上游平均雨强mm/h", "原始值上游最大雨强mm/h", "原始值上游30分钟雨量mm", "原始值上游1小时雨量mm"]
XSAT_FIELDS = ["时间(南非)", "H60B上游雨强mm/h", "H63上游雨强mm/h"]
RDT_FIELDS = ["时间(南非)", "纬度", "经度", "距住所km", "方位", "阶段", "云顶最低温度°C", "对流雨强mm/h", "移动方向°", "移速km/h", "面积km2", "持续分钟", "云顶降温速率"]
METAR_IDS = {"FAIR": "比勒陀利亚 Irene", "FAWK": "Waterkloof", "FAWB": "Wonderboom", "FAOR": "OR Tambo 机场", "FALA": "Lanseria 机场", "FAGM": "Rand 机场"}
METAR_FIELDS = ["时间(南非)", "站", "站名", "距你家km", "天气", "降水", "强度", "卫星站点雨强mm/h", "卫星5km内最大雨强mm/h", "原文"]
FC_FIELDS = ["发布时间(南非)", "模式", "0-6h mm", "6-12h mm", "12-24h mm", "0-6h最大CAPE", "0-6h报雷暴", "P≥1mm 0-6h %", "P≥10mm 0-6h %"]
LEVEL_NAMES = ["绿", "黄", "橙", "红"]
DIRS = "北 东北 东 东南 南 西南 西 西北".split()


def get(url, tries=3, timeout=60):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "stream-flood-logger (github.com/xieyuchen18-eng/moreleta-flood-alert)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read(), r.headers.get("content-type", "")
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(5)


def read_config(index_html):
    s = open(index_html, encoding="utf-8").read()
    ring = json.loads(re.search(r"const WS_RING = (\[\[.*?\]\]);", s).group(1))
    d = re.search(r"const DEF = \{(.*?)\};", s, re.S).group(1)
    num = lambda k: float(re.search(rf"\b{k}:\s*(-?[\d.]+)", d).group(1))
    C = {k: num(k) for k in ("lat", "lon", "clat", "clon", "y30", "o30", "r30", "y", "o", "r", "rateY", "wet24")}
    C["ring"] = ring
    return C


def in_poly(LAT, LON, poly):
    """向量化射线法：LAT/LON 为数组"""
    inside = np.zeros(np.shape(LAT), bool)
    j = len(poly) - 1
    for i in range(len(poly)):
        yi, xi = poly[i]; yj, xj = poly[j]
        if yi != yj:
            cond = (yi > LAT) != (yj > LAT)
            xint = (xj - xi) * (LAT - yi) / (yj - yi) + xi
            inside ^= cond & (LON < xint)
        j = i
    return inside


def km(lat0, lon0, LAT, LON):
    return np.hypot((LON - lon0) * 111.32 * math.cos(math.radians(lat0)), (LAT - lat0) * 111.0)


def bearing(lat0, lon0, lat, lon):
    b = math.degrees(math.atan2((lon - lon0) * 111.32 * math.cos(math.radians(lat0)), (lat - lat0) * 111.0)) % 360
    return DIRS[int(((b + 22.5) % 360) // 45)]


def fnum(v, d=1):
    return "" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.{d}f}"


# ---------------------------------------------------------------- 卫星（EUMETSAT MTG）
def latest(layer):
    t, _ = get(f"{WMS}/{layer}/ows?service=WMS&request=GetCapabilities&version=1.3.0&_={int(time.time())}")
    m = re.search(rb'name="time"[^>]*default="([^"]+)"', t)
    return datetime.fromisoformat(m.group(1).decode().replace("Z", "+00:00"))


def wms(layer, t, G):
    u = (f"{WMS}/{layer}/ows?service=WMS&version=1.3.0&request=GetMap&layers={layer}&styles=&crs=EPSG:4326"
         f"&bbox={G['s']},{G['w']},{G['n']},{G['e']}&width={N}&height={N}&format=image/png&transparent=true"
         f"&time={t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.000Z')}")
    try:
        b, ct = get(u)
    except Exception:
        return None
    if "png" not in ct:
        return None
    return np.asarray(Image.open(io.BytesIO(b)).convert("RGBA")).astype(np.int32)


def rain_rate(img):
    rgb, a = img[..., :3].astype(float), img[..., 3]
    d = ((rgb[..., None, :] - PAL_RGB) ** 2).sum(-1)
    return np.where(a > 0, PAL_V[d.argmin(-1)], 0.0)


def light_level(img):
    g, a = img[..., 1], img[..., 3]
    return np.where(a > 0, np.where(g < 80, 3, np.where(g < 200, 2, 1)), 0)


# ---------------------------------------------------------------- 雷达（NWU Lekwena）
def merc_y(lat):
    return np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))


def radar_frames(C, t_from):
    """返回 [(时间, 上游各像元 dBZ 数组, 50 km 内强回波距上游最近距离)]；失败返回 []"""
    try:
        man = json.loads(get(LEK + f"frames.json?_={int(time.time())}", timeout=30)[0])
        (s, w), (n, e) = man["bounds"]
        W, H = man["size"]
        xs = (np.arange(W) + .5) / W * (e - w) + w
        lats = np.degrees(2 * np.arctan(np.exp(merc_y(n) - (np.arange(H) + .5) / H * (merc_y(n) - merc_y(s)))) - np.pi / 2)
        dlat, dlon = 60 / 111.0, 60 / (111.32 * math.cos(math.radians(C["clat"])))   # 只取上游 60 km 内的窗口
        yi = np.flatnonzero(np.abs(lats - C["clat"]) <= dlat); xi = np.flatnonzero(np.abs(xs - C["clon"]) <= dlon)
        if not yi.size or not xi.size:
            return []
        LON, LAT = np.meshgrid(xs[xi], lats[yi])
        dc = km(C["clat"], C["clon"], LAT, LON)
        mask = in_poly(LAT, LON, C["ring"])
        if not mask.any():
            mask = dc == dc.min()
        out = []
        for f in man["frames"]:
            t = datetime.fromisoformat(f["t"].replace("Z", "+00:00"))
            if t <= t_from:
                continue
            try:
                a = np.asarray(Image.open(io.BytesIO(get(LEK + f["c"], timeout=30)[0])).convert("LA"))
            except Exception:
                continue
            a = a[yi[0]:yi[-1] + 1, xi[0]:xi[-1] + 1]
            dbz = np.where((a[..., 0] > 0) & (a[..., 1] > 0), a[..., 0].astype(float) - 33.0, np.nan)
            strong = (dbz >= 40) & (dc <= 50)
            out.append((t, dbz[mask], float(dc[strong].min()) if strong.any() else None))
        return out
    except Exception as ex:
        print("雷达失败：", ex)
        return []


def dbz_rate(dbz):
    d = np.where(np.isnan(dbz) | (dbz < 15), np.nan, np.minimum(dbz, 55))
    return np.where(np.isnan(d), 0.0, ((10 ** (np.nan_to_num(d) / 10)) / 200) ** (1 / 1.6))


# ---------------------------------------------------------------- 其他
def saws(C):
    try:
        data = json.loads(get(SAWS, timeout=30)[0])
    except Exception as ex:
        print("SAWS 失败：", ex); return None
    now = datetime.now(SAST).replace(tzinfo=None)
    hits = []
    for w in data:
        try:
            poly = [tuple(map(float, p.split(","))) for p in (w.get("polygon") or "").split()]
            if not poly or datetime.fromisoformat(w["expires"][:19]) <= now:
                continue
            if in_poly(np.array([C["lat"]]), np.array([C["lon"]]), poly)[0]:
                txt = next((str(w[k]) for k in ("event", "headline", "title", "warningType", "description") if w.get(k)), "预警")
                lv = next((str(w[k]) for k in ("level", "impactLevel", "severity") if w.get(k)), "")
                hits.append((lv + " " + txt).strip()[:60])
        except Exception:
            continue
    return "；".join(dict.fromkeys(hits))


def open_meteo(C):
    try:
        q = (f"https://api.open-meteo.com/v1/forecast?latitude={C['clat']}&longitude={C['clon']}&timezone=Africa%2FJohannesburg"
             f"&hourly=precipitation,cape,soil_moisture_0_to_1cm,soil_moisture_1_to_3cm,soil_moisture_3_to_9cm&past_hours=24&forecast_hours=7")
        h = json.loads(get(q)[0])["hourly"]
        now = datetime.now(SAST)
        ts = [datetime.fromisoformat(s).replace(tzinfo=SAST) for s in h["time"]]
        k = next((i for i, x in enumerate(ts) if x > now), len(ts))
        sm = [h[v][max(0, k - 1)] for v in ("soil_moisture_0_to_1cm", "soil_moisture_1_to_3cm", "soil_moisture_3_to_9cm") if v in h]
        sm = [x for x in sm if x is not None]
        return {"past24": sum(v or 0 for v in h["precipitation"][max(0, k - 24):k]),
                "n1": h["precipitation"][k] if k < len(ts) else None,
                "n6": sum(v or 0 for v in h["precipitation"][k:k + 6]),
                "cape": max([v or 0 for v in h["cape"][k:k + 6]] or [0]),
                "soil": sum(sm) / len(sm) if sm else None}
    except Exception as ex:
        print("Open-Meteo 失败：", ex); return {}


def write_rows(fn, fields, rows):
    """追加行；表头变了（新增列）就把旧文件补齐空列重写"""
    os.makedirs(os.path.dirname(fn), exist_ok=True)
    old = list(csv.reader(open(fn, encoding="utf-8-sig"))) if os.path.exists(fn) else []
    if old and old[0] != fields:
        old = [fields] + [r + [""] * (len(fields) - len(r)) for r in old[1:]]
    elif not old:
        old = [fields]
    with open(fn, "w", newline="", encoding="utf-8-sig") as fh:
        csv.writer(fh).writerows(old + rows)


def forecast_log(C, root):
    """每小时记一次多模式 + 集合预报（上游中心）"""
    issue = datetime.now(SAST).replace(minute=0, second=0, microsecond=0)
    fn = os.path.join(root, "fc", issue.strftime("%Y-%m") + ".csv")
    key = issue.strftime("%Y-%m-%d %H:%M")
    if os.path.exists(fn) and any(r and r[0] == key for r in csv.reader(open(fn, encoding="utf-8-sig"))):
        return 0
    base = f"latitude={C['clat']}&longitude={C['clon']}&timezone=Africa%2FJohannesburg&forecast_hours=26"
    try:
        m = json.loads(get(f"https://api.open-meteo.com/v1/forecast?{base}&hourly=precipitation,cape,weather_code&models="
                           + ",".join(k for k, _ in MODELS))[0])["hourly"]
    except Exception as ex:
        print("多模式失败：", ex); return 0
    ts = [datetime.fromisoformat(s).replace(tzinfo=SAST) for s in m["time"]]
    blk = lambda a, b: [i for i, t in enumerate(ts) if issue + timedelta(hours=a) < t <= issue + timedelta(hours=b)]
    i06, i612, i1224 = blk(0, 6), blk(6, 12), blk(12, 24)
    rows = []
    for k, name in MODELS:
        p = m.get("precipitation_" + k)
        if not p or all(v is None for v in p):
            continue
        s = lambda ii: sum(p[i] or 0 for i in ii)
        cape = m.get("cape_" + k) or []; wc = m.get("weather_code_" + k) or []
        rows.append([key, name, fnum(s(i06)), fnum(s(i612)), fnum(s(i1224)),
                     fnum(max([cape[i] or 0 for i in i06] or [0]), 0) if cape else "",
                     int(any((wc[i] or 0) >= 95 for i in i06)) if wc else "", "", ""])
    try:
        e = json.loads(get(f"https://ensemble-api.open-meteo.com/v1/ensemble?{base}&hourly=precipitation&models={ENS_MODELS}")[0])["hourly"]
        ets = [datetime.fromisoformat(s).replace(tzinfo=SAST) for s in e["time"]]
        ii = [i for i, t in enumerate(ets) if issue < t <= issue + timedelta(hours=6)]
        mem = [sum(v[i] or 0 for i in ii) for k, v in e.items() if k.startswith("precipitation") and any(x is not None for x in v)]
        if mem:
            rows.append([key, f"集合预报（{len(mem)} 成员）", fnum(float(np.median(mem))), "", "", "", "",
                         f"{100 * sum(x >= 1 for x in mem) / len(mem):.0f}", f"{100 * sum(x >= 10 for x in mem) / len(mem):.0f}"])
    except Exception as ex:
        print("集合预报失败：", ex)
    if rows:
        write_rows(fn, FC_FIELDS, rows)
    return len(rows)


# ---------------------------------------------------------------- 机场地面观测（METAR）：附近有没有在下雨的"真值"
WX_NAMES = {"RA": "雨", "DZ": "毛毛雨", "SHRA": "阵雨", "TSRA": "雷雨", "TS": "雷暴", "GR": "冰雹", "GS": "小冰雹", "UP": "不明降水", "SN": "雪"}


def parse_wx(raw):
    """返回 (中文天气, 降水 1/0/None, 强度)。AUTO 站天气组是 // 时返回 None（不知道）。"""
    toks = raw.split()
    body = toks[:toks.index("RMK")] if "RMK" in toks else toks
    body = [t for t in body if t not in ("NOSIG", "BECMG", "TEMPO")]
    if "TEMPO" in raw or "BECMG" in raw:   # 趋势预报部分不算实况
        cut = min(i for i, t in enumerate(raw.split()) if t in ("TEMPO", "BECMG"))
        body = raw.split()[:cut]
    wx, precip, inten = [], 0, ""
    for t in body[2:]:
        if t in ("VCSH", "VCTS"):
            wx.append("附近有阵雨" if t == "VCSH" else "附近有雷暴"); continue
        m = re.fullmatch(r"(\+|-|VC)?((?:TS|SH)?(?:RA|DZ|GR|GS|UP|SN)*|TS)", t)
        if not m or not m.group(2) or not re.search(r"RA|DZ|GR|GS|UP|SN|TS", m.group(2)):
            r = re.fullmatch(r"RE(TS|SH)?(RA|DZ|GR|GS|UP)", t)
            if r:
                wx.append("刚下过" + WX_NAMES.get((r.group(1) or "") + r.group(2), WX_NAMES.get(r.group(2), "雨")))
            continue
        code, pre = m.group(2), m.group(1) or ""
        name = WX_NAMES.get(code) or WX_NAMES.get(code.replace("SH", "").replace("TS", ""), code)
        if code.startswith("TS") and code != "TS":
            name = "雷雨"
        elif code.startswith("SH"):
            name = "阵雨" if "RA" in code else name
        if pre == "VC":
            wx.append("附近有" + name); continue
        if code == "TS":
            wx.append("雷暴（站上无雨）"); continue
        precip = 1
        inten = "小" if pre == "-" else "大" if pre == "+" else "中"
        wx.append(("小" if pre == "-" else "大" if pre == "+" else "") + name)
    if not wx and re.search(r"\s//\s|\s//////\s|AUTO", raw) and not re.search(r"\b(NSW|CAVOK)\b", raw):
        if "AUTO" in raw and " // " in f" {raw} ":
            return "自动站不报天气", None, ""
    return ("、".join(wx) or "无降水"), precip, inten


def metar_log(C, root, G, rain, frame_at):
    try:
        data = json.loads(get("https://aviationweather.gov/api/data/metar?ids=" + ",".join(METAR_IDS) + "&format=json&hours=6", timeout=40)[0])
    except Exception as ex:
        print("METAR 失败：", ex); return [], 0
    rows, latest_ = [], {}
    for d in data:
        try:
            sid, raw = d["icaoId"], d["rawOb"]
            t = datetime.fromtimestamp(int(d["obsTime"]), UTC)
        except Exception:
            continue
        wx, precip, inten = parse_wx(raw)
        lat, lon = float(d.get("lat")), float(d.get("lon"))
        dist = float(km(C["lat"], C["lon"], np.array(lat), np.array(lon)))
        # 卫星：取观测时刻所在的 10 分钟帧，站点像元和 5 km 内最大值（卫星有视差，云顶越高位置偏得越多）
        ft = t.replace(minute=t.minute // 10 * 10, second=0, microsecond=0)
        r = frame_at(ft)
        sc = s5 = None
        if r is not None:
            x = int((lon - G["w"]) / (G["e"] - G["w"]) * N); y = int((G["n"] - lat) / (G["n"] - G["s"]) * N)
            if 0 <= x < N and 0 <= y < N:
                k = max(1, int(round(5 / (2 * LA * 111.0 / N))))
                sc = float(r[y, x]); s5 = float(r[max(0, y - k):y + k + 1, max(0, x - k):x + k + 1].max())
        row = [t.astimezone(SAST).strftime("%Y-%m-%d %H:%M"), sid, METAR_IDS.get(sid, sid), f"{dist:.0f}", wx,
               "" if precip is None else str(precip), inten, fnum(sc), fnum(s5), raw]
        rows.append(row)
        if sid not in latest_ or t > latest_[sid][0]:
            latest_[sid] = (t, {"id": sid, "name": METAR_IDS.get(sid, sid), "dist": round(dist), "time": row[0], "wx": wx, "precip": precip, "raw": raw})
    # 去重写入
    n = 0
    by_month = {}
    for r_ in rows:
        by_month.setdefault(r_[0][:7], []).append(r_)
    for m, rr in by_month.items():
        fn = os.path.join(root, "metar", m + ".csv")
        have = set()
        if os.path.exists(fn):
            have = {(x[0], x[1]) for x in csv.reader(open(fn, encoding="utf-8-sig")) if len(x) > 1}
        new = sorted([x for x in rr if (x[0], x[1]) not in have], key=lambda x: (x[0], x[1]))
        if new:
            write_rows(fn, METAR_FIELDS, new); n += len(new)
    return [v[1] for v in sorted(latest_.values(), key=lambda v: v[1]["dist"])], n


# ---------------------------------------------------------------- 卫星原始数值、交叉验证卫星、RDT 雷暴单体
def catch_bbox(C):
    la = [p[0] for p in C["ring"]]; lo = [p[1] for p in C["ring"]]
    return min(la) - .01, max(la) + .01, min(lo) - .01, max(lo) + .01


def tiff_bands(b):
    """最小 GeoTIFF 解析：未压缩、按块或条带、浮点或整数"""
    import struct
    le = b[:2] == b"II"; e = "<" if le else ">"
    u16 = lambda o: struct.unpack_from(e + "H", b, o)[0]; u32 = lambda o: struct.unpack_from(e + "I", b, o)[0]
    ifd = u32(4); n = u16(ifd); T = {}
    for i in range(n):
        o = ifd + 2 + i * 12; tag, typ, cnt = u16(o), u16(o + 2), u32(o + 4)
        sz = [0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8, 4, 8][typ] * cnt; off = o + 8 if sz <= 4 else u32(o + 8)
        T[tag] = [u16(off + 2 * k) if typ == 3 else u32(off + 4 * k) if typ == 4 else b[off + k] for k in range(min(cnt, 256))]
    W, H, bps = T[256][0], T[257][0], T[258][0]; spp = T.get(277, [1])[0]; flt = T.get(339, [1])[0] == 3; tiled = 324 in T
    tw = T[322][0] if tiled else W; th = T[323][0] if tiled else T.get(278, [H])[0]; offs = T[324] if tiled else T[273]
    dt = np.dtype(("f" if flt else "u") + str(bps // 8)).newbyteorder("<" if le else ">")
    out = np.zeros((spp, H, W)); tx = -(-W // tw)
    for k, o in enumerate(offs):
        x0, y0 = ((k % tx) * tw, (k // tx) * th) if tiled else (0, k * th)
        blk = np.frombuffer(b, dt, count=tw * th * spp, offset=o).reshape(th, tw, spp)
        h, w = min(th, H - y0), min(tw, W - x0)
        out[:, y0:y0 + h, x0:x0 + w] = blk[:h, :w].transpose(2, 0, 1)
    return out


def raw_catch(C, t):
    s0, n0, w0, e0 = catch_bbox(C); M = 14
    try:
        b, ct = get(f"{WMS}/ows?service=WCS&version=1.0.0&request=GetCoverage&coverage=mtg_fd:h40b&crs=EPSG:4326&bbox={w0},{s0},{e0},{n0}"
                    f"&width={M}&height={M}&format=GeoTIFF&time={t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.000Z')}", tries=2, timeout=30)
        if "tiff" not in ct:
            return None
        v = tiff_bands(b)[0]
    except Exception:
        return None
    yy, xx = np.mgrid[0:M, 0:M] + .5
    LAT = n0 - yy / M * (n0 - s0); LON = w0 + xx / M * (e0 - w0)
    m = in_poly(LAT, LON, C["ring"])
    if not m.any():
        return None
    vv = np.where(v > 0, v, 0)[m]
    return float(vv.mean()), float(vv.max())


H60_RAMP = [(0, 255, 255, 204), (.2, 227, 244, 192), (1, 198, 232, 179), (2, 162, 218, 183), (3, 126, 204, 186), (5, 96, 194, 191), (7, 65, 183, 196),
            (10, 47, 164, 194), (15, 29, 145, 191), (20, 32, 120, 180), (30, 34, 94, 168), (50, 12, 44, 133)]
_lut = []
for k in range(len(H60_RAMP) - 1):
    a, b_ = np.array(H60_RAMP[k], float), np.array(H60_RAMP[k + 1], float)
    for j in range(20):
        _lut.append(a + (b_ - a) * j / 20)
_lut.append(np.array(H60_RAMP[-1], float)); H60_LUT = np.array(_lut)


def xsat_catch(C, ws, layer, t):
    s0, n0, w0, e0 = catch_bbox(C); M = 16
    try:
        b, ct = get(f"https://view.eumetsat.int/geoserver/{ws}/{layer}/ows?service=WMS&version=1.3.0&request=GetMap&layers={layer}&styles=&crs=EPSG:4326"
                    f"&bbox={s0},{w0},{n0},{e0}&width={M}&height={M}&format=image/png&transparent=true&time={t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S.000Z')}", tries=2, timeout=30)
        if "png" not in ct:
            return None
        img = np.asarray(Image.open(io.BytesIO(b)).convert("RGBA")).astype(float)
    except Exception:
        return None
    d = ((img[..., None, :3] - H60_LUT[:, 1:]) ** 2).sum(-1)
    val = np.where((img[..., 3] > 0) & (d.min(-1) < 900), H60_LUT[d.argmin(-1), 0], 0.0)
    yy, xx = np.mgrid[0:M, 0:M] + .5
    m = in_poly(n0 - yy / M * (n0 - s0), w0 + xx / M * (e0 - w0), C["ring"])
    return float(val[m].mean()) if m.any() else None


def last_time(fn_glob):
    import glob
    for fn in sorted(glob.glob(fn_glob))[::-1]:
        rows = list(csv.reader(open(fn, encoding="utf-8-sig")))
        if len(rows) > 1:
            return datetime.strptime(rows[-1][0], "%Y-%m-%d %H:%M").replace(tzinfo=SAST)
    return None


def slots(layer_ws, layer, last, step_min=15, back_h=6):
    t, _ = get(f"https://view.eumetsat.int/geoserver/{layer_ws}/{layer}/ows?service=WMS&request=GetCapabilities&version=1.3.0&_={int(time.time())}")
    t0 = datetime.fromisoformat(re.search(rb'name="time"[^>]*default="([^"]+)"', t).group(1).decode().replace("Z", "+00:00"))
    first = t0 - timedelta(hours=back_h)
    if last:
        first = max(first, last + timedelta(minutes=step_min))
    out = []
    while t0 >= first:
        out.append(t0); t0 -= timedelta(minutes=step_min)
    return out[::-1]


def xsat_log(C, root):
    try:
        ts = slots("msg_fes", "h60b", last_time(os.path.join(root, "xsat", "*.csv")))
    except Exception as ex:
        print("H60B 时次失败：", ex); return 0
    a = list(POOL.map(lambda t: xsat_catch(C, "msg_fes", "h60b", t), ts)); b = list(POOL.map(lambda t: xsat_catch(C, "msg_iodc", "h63", t), ts))
    rows = [[t.astimezone(SAST).strftime("%Y-%m-%d %H:%M"), fnum(x, 2), fnum(y, 2)] for t, x, y in zip(ts, a, b)]
    rows = [r for r in rows if r[1] or r[2]]
    for m in sorted({r[0][:7] for r in rows}):
        write_rows(os.path.join(root, "xsat", m + ".csv"), XSAT_FIELDS, [r for r in rows if r[0][:7] == m])
    return len(rows)


def rdt_log(C, root):
    try:
        ts = slots("msg_fes", "rdt", last_time(os.path.join(root, "rdt", "*.csv")))
    except Exception as ex:
        print("RDT 时次失败：", ex); return 0
    def fetch(t):
        q = f"time='{t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}' AND BBOX(the_geom,{C['lat'] - 1.4:.2f},{C['lon'] - 1.6:.2f},{C['lat'] + 1.4:.2f},{C['lon'] + 1.6:.2f})"
        try:
            return json.loads(get("https://view.eumetsat.int/geoserver/msg_fes/ows?service=WFS&version=2.0.0&request=GetFeature&typeNames=msg_fes:rdt"
                                  "&outputFormat=application/json&CQL_FILTER=" + urllib.parse.quote(q), tries=2, timeout=40)[0])
        except Exception:
            return None
    res = list(POOL.map(fetch, ts))
    rows = []
    for t, j in zip(ts, res):
        if j is None:
            continue
        key = t.astimezone(SAST).strftime("%Y-%m-%d %H:%M"); n = 0
        for f in j.get("features", []):
            p = f["properties"]; lon, lat = p["point"]["coordinates"]
            d = float(km(C["lat"], C["lon"], np.array(lat), np.array(lon)))
            if d > 150:
                continue
            ring = (f.get("geometry") or {}).get("coordinates", [[[]]])[0][0]
            kx = 111.32 * math.cos(math.radians(lat))
            area = abs(sum(ring[i - 1][0] * kx * ring[i][1] * 111 - ring[i][0] * kx * ring[i - 1][1] * 111 for i in range(len(ring)))) / 2 if ring else 0
            rows.append([key, f"{lat:.3f}", f"{lon:.3f}", f"{d:.0f}", bearing(C["lat"], C["lon"], lat, lon), p.get("PhaseLife", ""),
                         fnum(p.get("BTmin")), fnum(p.get("CRainRate")), fnum(p.get("MvtDirecti"), 0), fnum(p.get("MvtSpeed")), f"{area:.0f}",
                         str(p.get("Duration", "")), fnum(p.get("CoolingRat"), 2)]); n += 1
        if not n:
            rows.append([key, "", "", "", "", "（150 km 内无单体）", "", "", "", "", "", "", ""])
    for m in sorted({r[0][:7] for r in rows}):
        write_rows(os.path.join(root, "rdt", m + ".csv"), RDT_FIELDS, [r for r in rows if r[0][:7] == m])
    return len(rows)


ARCHIVE_README = """# 溪流洪水预警 · 数据存档

本分支由 GitHub Actions 自动维护（南非时间，CSV 可直接用 Excel 打开）。

| 目录 / 文件 | 内容 | 频率 |
|---|---|---|
| logs/YYYY-MM.csv | 实况：卫星降水（图像分档值与原始数值）、闪电、雷达、土壤湿度、SAWS 预警、观测等级 | 每 10 分钟一行 |
| fc/YYYY-MM.csv | 数值预报存档：9 个全球模式与 6 套集合预报对上游 0–24 小时雨量的预报 | 每小时 |
| xsat/YYYY-MM.csv | 交叉验证卫星：H60B（MSG 0°）与 H63（Meteosat 印度洋）上游雨强 | 每 15 分钟 |
| rdt/YYYY-MM.csv | MSG NWC SAF 快速发展雷暴（RDT）：住所 150 km 内对流单体的位置、阶段、云顶温度、雨强、移动 | 每 15 分钟 |
| metar/YYYY-MM.csv | 附近机场 METAR 观测及当时卫星读数 | 约每 30 分钟 |
| radar/YYYY-MM.csv | 雷暴期间云端雷达分析（上游雷达雨量、最大回波、逼近单体） | 运行期间每 3 分钟 |
| trip/obs-YYYY-MM.csv | 外出行程实况：住所至中龙山途经点和目的地的卫星雨强（10 km 内最大）、最近闪电距离（50 km 内） | 每 10 分钟一行 |
| trip/fc-YYYY-MM.csv | 外出行程预报：上述地点未来 48 小时逐 3 小时雨量、概率、雷暴模式数、高空要素 | 约每 6 小时 |
| obs/observations.json | 水情记录（网页上传） | 记录时 |
| obs/pagelog/*.csv | 各设备网页的预警判断记录（等级、依据、各数据源数值） | 约每 30 分钟上传 |
| calib.json | 自我校正结果 | 每次运行 |
| latest.json / radar_now.json | 最新机场观测与雷达状态 / 最新雷达分析 | 实时覆盖 |
"""


# ---------------------------------------------------------------- 主流程
def main(index_html, root):
    C = read_config(index_html)
    log_dir = os.path.join(root, "logs")
    lo = LA * 111.0 / (111.32 * math.cos(math.radians(C["lat"])))
    G = {"s": C["lat"] - LA, "n": C["lat"] + LA, "w": C["lon"] - lo, "e": C["lon"] + lo}
    kmpp = 2 * LA * 111.0 / N
    area = kmpp * kmpp
    yy, xx = np.mgrid[0:N, 0:N] + .5
    LAT = G["n"] - yy / N * (G["n"] - G["s"]); LON = G["w"] + xx / N * (G["e"] - G["w"])
    catch = in_poly(LAT, LON, C["ring"])
    dH, dC = km(C["lat"], C["lon"], LAT, LON), km(C["clat"], C["clon"], LAT, LON)
    if not catch.any():
        catch = dC == dC.min()

    n_fc = forecast_log(C, root)

    last = None
    if os.path.isdir(log_dir):
        for f in sorted(os.listdir(log_dir))[-2:]:
            rows = list(csv.reader(open(os.path.join(log_dir, f), encoding="utf-8-sig")))
            if len(rows) > 1:
                last = datetime.strptime(rows[-1][0], "%Y-%m-%d %H:%M").replace(tzinfo=SAST)

    tR, tL = latest("h40b"), latest("li_afa")
    rain = {}

    def frame_at(t):
        if t > tR:
            return None
        if t not in rain:
            im = wms("h40b", t, G)
            rain[t] = rain_rate(im) if im is not None else None
        return rain[t]
    mlatest, n_metar = metar_log(C, root, G, rain, frame_at)
    n_xs, n_rdt = xsat_log(C, root), rdt_log(C, root)
    print(f"交叉卫星 {n_xs} 行，RDT {n_rdt} 行")
    try:
        open(os.path.join(root, "README.md"), "w", encoding="utf-8").write(ARCHIVE_README)
    except Exception:
        pass
    try:
        rl = None
        try:
            man = json.loads(get(LEK + f"frames.json?_={int(time.time())}", tries=2, timeout=30)[0])
            rl = datetime.fromisoformat(man["frames"][-1]["t"].replace("Z", "+00:00")).astimezone(SAST).strftime("%Y-%m-%d %H:%M")
        except Exception as ex:
            print("雷达状态失败：", ex)
        json.dump({"updated": datetime.now(SAST).strftime("%Y-%m-%d %H:%M"), "metar": mlatest, "radar_last": rl},
                  open(os.path.join(root, "latest.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception as ex:
        print("latest.json 失败：", ex)
    BACK = timedelta(hours=12)   # GitHub 的定时任务经常几个小时才跑一次，所以每次最多往回补 12 小时
    first = max(tR - BACK, last + timedelta(minutes=10)) if last else tR - timedelta(hours=3)
    targets = []
    t = tR
    while t >= first:
        targets.append(t); t -= timedelta(minutes=10)
    targets.reverse()
    if not targets:
        print(f"没有新的卫星时次；预报 {n_fc} 行，机场观测 {n_metar} 行"); return

    ft = []
    t = targets[0] - timedelta(minutes=50)
    while t <= tR:
        if t not in rain:
            ft.append(t)
        t += timedelta(minutes=10)
    for t, im in zip(ft, POOL.map(lambda t: wms("h40b", t, G), ft)):
        rain[t] = rain_rate(im) if im is not None else None
    rain = {k: v for k, v in rain.items() if v is not None}
    lt_ = []
    t = targets[0] - timedelta(minutes=5)
    while t <= min(tL, targets[-1]):
        lt_.append(t); t += timedelta(minutes=5)
    light = {t: light_level(im) for t, im in zip(lt_, POOL.map(lambda t: wms("li_afa", t, G), lt_)) if im is not None}

    rad = radar_frames(C, targets[0] - timedelta(minutes=40))
    om = open_meteo(C)
    warn = saws(C)

    rts = []
    t = targets[0] - timedelta(minutes=50)
    while t <= tR:
        rts.append(t); t += timedelta(minutes=10)
    raw = {t: r_ for t, r_ in zip(rts, POOL.map(lambda t: raw_catch(C, t), rts)) if r_}
    f = .85 if om.get("past24", 0) >= C["wet24"] else 1
    mean = lambda r: float(r[catch].mean())
    near = dH <= 30
    zero = np.zeros((N, N), int)
    out = []
    for t in targets:
        if t not in rain:
            continue
        r = rain[t]
        acc = lambda mins: sum(mean(rain[t - timedelta(minutes=10 * i)]) / 6 for i in range(mins // 10) if (t - timedelta(minutes=10 * i)) in rain)
        o30, o60 = acc(30), acc(60)
        lf = np.maximum(light.get(t, zero), light.get(t - timedelta(minutes=5), zero))
        has = (lf > 0) & (dC <= 100)
        ld, ldir = None, ""
        if has.any():
            ld = float(np.where(has, dC, 1e9).min())
            kh = int(np.argmin(np.where(has, dH, 1e9))); ldir = bearing(C["lat"], C["lon"], float(LAT.flat[kh]), float(LON.flat[kh]))
        lvl = 0
        for i, t30, t60 in ((3, C["r30"], C["r"]), (2, C["o30"], C["o"]), (1, C["y30"], C["y"])):
            if o30 >= t30 * f or o60 >= t60 * f:
                lvl = i; break
        # 雷达：本时次前 10 分钟内的帧取平均；30 分钟雨量 = 30 分钟内各帧平均雨强 × 0.5 h
        fr10 = [x for x in rad if t - timedelta(minutes=10) < x[0] <= t]
        fr30 = [x for x in rad if t - timedelta(minutes=30) < x[0] <= t]
        r_mean = float(np.mean([dbz_rate(x[1]).mean() for x in fr10])) if fr10 else None
        mx = [float(np.nanmax(x[1])) for x in fr10 if not np.all(np.isnan(x[1]))]
        r_max = max(mx) if mx else None
        r30 = float(np.mean([dbz_rate(x[1]).mean() for x in fr30])) * 0.5 if len(fr30) >= 4 else None
        strong = [x[2] for x in fr10 if x[2] is not None]
        is_last = t == targets[-1]
        L = lambda v, d=1: fnum(v, d) if is_last else ""
        out.append([t.astimezone(SAST).strftime("%Y-%m-%d %H:%M"), fnum(mean(r)), fnum(float(r[catch].max())),
                    fnum(o30), fnum(o60), fnum(float(r[near].max())), f"{(r[near] >= C['rateY']).sum() * area:.0f}",
                    fnum(ld, 0), f"{((lf > 0) & (dH <= 15)).sum() * area:.0f}", f"{((lf > 0) & (dH <= 30)).sum() * area:.0f}",
                    LEVEL_NAMES[lvl], L(om.get("past24")), L(om.get("n1")), L(om.get("n6")), L(om.get("cape"), 0),
                    fnum(r_mean), fnum(r_max, 0), fnum(r30), fnum(min(strong), 0) if strong else "",
                    str(len(fr10)) if rad else "", ldir, L(om.get("soil"), 3), (warn or "无") if is_last and warn is not None else "",
                    fnum(raw[t][0], 2) if t in raw else "", fnum(raw[t][1], 2) if t in raw else "",
                    fnum(sum(raw[t - timedelta(minutes=10 * i)][0] / 6 for i in range(3) if t - timedelta(minutes=10 * i) in raw), 2) if t in raw else "",
                    fnum(sum(raw[t - timedelta(minutes=10 * i)][0] / 6 for i in range(6) if t - timedelta(minutes=10 * i) in raw), 2) if t in raw else ""])

    by_month = {}
    for row in out:
        by_month.setdefault(row[0][:7], []).append(row)
    for m, rows in by_month.items():
        write_rows(os.path.join(log_dir, m + ".csv"), FIELDS, rows)
    print(f"实况 {len(out)} 行（{out[0][0] if out else ''} → {out[-1][0] if out else ''}），雷达帧 {len(rad)}，预报 {n_fc} 行，机场观测 {n_metar} 行")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
