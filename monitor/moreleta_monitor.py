#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Moreleta Spruit 实时雷达洪水预警（本机运行版）
=============================================
为什么需要它：网页版只能用卫星数据（约 20–30 分钟延迟）。NWU Lekwena 雷达每 ~3 分钟一帧、
延迟约 2 分钟，但它不允许网页跨站读取数据，只有在你自己电脑上运行的程序才能读。

数据源（全部免费、无需注册）：
  1. NWU Lekwena C 波段雷达（Potchefstroom，半径 200 km，0.5 km 分辨率，~3 分钟一帧）
       - 反射率 → 雨强 → 上游集水区面雨量
       - 雷达自带的风暴追踪（位置、强度、移动方向和速度）→ 风暴何时进入上游
  2. 南非气象局（SAWS）官方预警（CAP 多边形）→ 你家是否在官方预警区内

用法：
  pip install pillow numpy
  python moreleta_monitor.py                         # 每 3 分钟检查一次，结果打印在窗口里
  python moreleta_monitor.py --ntfy 你的主题名        # 同时推送到手机（ntfy App）
  python moreleta_monitor.py --once                  # 只查一次
  python moreleta_monitor.py --demo                  # 离线演示（模拟一个雷暴逼近）

注意：你家距雷达约 150 km，雷达波束在该处高约 2.5–3 km，强对流看得清，弱降水可能偏小。
本程序为个人辅助工具，阈值为经验值，不能替代 SAWS 及市政官方预警。
"""
import argparse, csv, io, json, math, os, sys, time, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta

try:
    import numpy as np
    from PIL import Image
except ImportError:
    sys.exit("缺少依赖，请先运行： pip install pillow numpy")

SAST = timezone(timedelta(hours=2))
UA = {"User-Agent": "moreleta-flood-alert/2.0 (personal, non-commercial; github.com/xieyuchen18-eng/moreleta-flood-alert)"}
LEK = "https://data.lekwenaradar.co.za/10/live05/"
SAWS = "https://www.weathersa.co.za/api/WarningAlerts"

LEVELS = [("绿色", "无明显风险", "\033[92m"), ("黄色", "注意：河水可能上涨", "\033[93m"),
          ("橙色", "短时洪水可能，远离河岸低洼处", "\033[38;5;208m"),
          ("红色", "短时洪水很可能发生，立即远离河道！", "\033[91m")]


# ------------------------------------------------------------------ 工具
def get(url, timeout=20):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()

def parse_t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def merc_y(lat):
    r = math.radians(lat)
    return math.log(math.tan(math.pi / 4 + r / 2))

def km_between(a, b):
    dy = (b[0] - a[0]) * 111.0
    dx = (b[1] - a[1]) * 111.32 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)

def move(p, km, bearing):
    return (p[0] + km * math.cos(math.radians(bearing)) / 111.0,
            p[1] + km * math.sin(math.radians(bearing)) / (111.32 * math.cos(math.radians(p[0]))))

def dbz_to_rate(dbz):
    """dBZ → mm/h（Marshall-Palmer），<15 dBZ 视为无雨，>55 截断以减少冰雹高估"""
    d = np.where(np.isnan(dbz) | (dbz < 15), np.nan, np.minimum(dbz, 55))
    return np.where(np.isnan(d), 0.0, ((10 ** (np.nan_to_num(d) / 10)) / 200) ** (1 / 1.6))


# ------------------------------------------------------------------ Lekwena 雷达
class Radar:
    def __init__(self):
        self.cache = {}           # 帧文件名 → 集水区像元的 dBZ 数组
        self.mask_key = None

    def _mask(self, man, cfg):
        """集水区圆内像元索引（网格为 Web Mercator，与 Lekwena 网页一致）"""
        key = (tuple(map(tuple, man["bounds"])), tuple(man["size"]), cfg.clat, cfg.clon, cfg.radius)
        if key == self.mask_key:
            return self.idx
        (s, w), (n, e) = man["bounds"]
        W, H = man["size"]
        xs = (np.arange(W) + .5) / W * (e - w) + w
        ys_m = merc_y(n) - (np.arange(H) + .5) / H * (merc_y(n) - merc_y(s))
        lats = np.degrees(2 * np.arctan(np.exp(ys_m)) - math.pi / 2)
        LON, LAT = np.meshgrid(xs, lats)
        dy = (LAT - cfg.clat) * 111.0
        dx = (LON - cfg.clon) * 111.32 * math.cos(math.radians(cfg.clat))
        self.idx = np.flatnonzero((np.hypot(dx, dy) <= cfg.radius).ravel())
        if self.idx.size == 0:
            raise RuntimeError("集水区不在雷达覆盖范围内")
        self.mask_key, self.cache = key, {}
        return self.idx

    def _decode(self, png, idx):
        im = Image.open(io.BytesIO(png)).convert("LA")
        a = np.asarray(im)
        v = a[..., 0].astype(float).ravel()[idx]
        alpha = a[..., 1].ravel()[idx]
        return np.where((v > 0) & (alpha > 0), v - 33.0, np.nan)   # dBZ = (v-1)*1 - 32

    def fetch(self, cfg, minutes=75):
        man = json.loads(get(LEK + "frames.json?_=%d" % time.time()))
        idx = self._mask(man, cfg)
        now = parse_t(man["frames"][-1]["t"])
        frames = [f for f in man["frames"] if (now - parse_t(f["t"])).total_seconds() <= minutes * 60]
        out = []
        for f in frames:
            if f["c"] not in self.cache:
                self.cache[f["c"]] = self._decode(get(LEK + f["c"]), idx)
            out.append({"t": parse_t(f["t"]), "dbz": self.cache[f["c"]], "s": f["s"], "ns": f.get("ns", 0)})
        for k in list(self.cache):                      # 清理旧帧
            if k not in {f["c"] for f in frames}:
                del self.cache[k]
        storms = json.loads(get(LEK + frames[-1]["s"])).get("storms", []) if frames[-1]["ns"] else []
        return out, storms


# ------------------------------------------------------------------ SAWS 官方预警
def point_in_poly(lat, lon, poly):
    inside, j = False, len(poly) - 1
    for i in range(len(poly)):
        yi, xi = poly[i]; yj, xj = poly[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-12) + xi:
            inside = not inside
        j = i
    return inside

def saws_warnings(cfg):
    try:
        data = json.loads(get(SAWS))
    except Exception as e:
        return None, f"SAWS 预警获取失败：{e}"
    now = datetime.now(SAST).replace(tzinfo=None)
    hits = []
    for w in data:
        try:
            poly = [tuple(map(float, p.split(","))) for p in (w.get("polygon") or "").split()]
            exp = datetime.fromisoformat(w["expires"][:19])
            if poly and exp > now and point_in_poly(cfg.lat, cfg.lon, poly):
                hits.append(w)
        except Exception:
            continue
    return hits, None


# ------------------------------------------------------------------ 分析与判断
def analyse(frames, storms, cfg):
    tl = frames[-1]["t"]
    rates = [dbz_to_rate(f["dbz"]) for f in frames]
    # 每帧代表到下一帧的时长（最多 6 分钟，缺帧不乱加）
    acc = []
    for i, f in enumerate(frames):
        nxt = frames[i + 1]["t"] if i + 1 < len(frames) else f["t"] + timedelta(minutes=3)
        dt_h = min(6, max(0.5, (nxt - f["t"]).total_seconds() / 60)) / 60
        acc.append((f["t"], float(rates[i].mean()) * dt_h, float(rates[i].max()), float(np.nanmax(f["dbz"])) if np.any(~np.isnan(f["dbz"])) else 0.0))
    since = lambda m: sum(a for t, a, _, _ in acc if (tl - t).total_seconds() < m * 60)
    obs30, obs60 = since(30), since(60)
    peak30 = max([p for t, _, p, _ in acc if (tl - t).total_seconds() < 30 * 60] or [0])
    dbz_now = acc[-1][3]
    frac_now = float((rates[-1] >= cfg.rate_y).mean())
    mean_now = float(rates[-1].mean())

    # 风暴追踪：强风暴（≥40 dBZ）若保持方向和速度，何时进入上游集水区
    c = (cfg.clat, cfg.clon)
    threats = []
    for st in storms:
        if st.get("dbz", 0) < 40:
            continue
        p0 = (st["lat"], st["lon"])
        rad = math.sqrt(max(st.get("area", 1), 1) / math.pi)
        d0 = km_between(c, p0)
        moving = 5 <= st.get("spd", 0) <= 100
        eta = 0 if d0 <= cfg.radius + rad else None
        if eta is None and moving:
            for m in range(1, 61):
                if km_between(c, move(p0, st["spd"] * m / 60, st["dir"])) <= cfg.radius + rad:
                    eta = m
                    break
        threats.append({"id": st["id"], "dbz": st["dbz"], "dist": d0, "spd": st.get("spd", 0),
                        "dir": st.get("dir", 0), "moving": moving, "eta": eta, "area": st.get("area", 0)})
    threats.sort(key=lambda x: (x["eta"] is None, x["eta"] if x["eta"] is not None else x["dist"]))
    # 外推 1 小时面雨量：当前雨强 + 即将到达的风暴（按其强度保守估计停留 15 分钟）
    fc60 = mean_now * 0.5   # 当前降雨按半小时衰减估计
    for th in threats:
        if th["eta"] is not None and th["eta"] <= 60:
            r_storm = float(dbz_to_rate(np.array([min(th["dbz"], 55.0)]))[0])
            cover = min(1.0, th["area"] / (math.pi * cfg.radius ** 2))
            fc60 += r_storm * 0.5 * cover * 0.25          # 平均强度约为核心一半 × 覆盖比例 × 15 分钟
    return dict(t=tl, obs30=obs30, obs60=obs60, peak30=peak30, dbz_now=dbz_now, frac_now=frac_now,
                mean_now=mean_now, fc60=fc60, threats=threats, nframes=len(frames))

def decide(a, saws, cfg):
    why, note, lvl = [], [], 0
    roll = max(a["obs60"], a["obs30"] + a["fc60"] / 2, a["fc60"])
    for i, t in ((3, cfg.r), (2, cfg.o), (1, cfg.y)):
        if roll >= t:
            lvl = i
            why.append(f"上游 1 小时面雨量（雷达实况+估计）约 {roll:.1f} mm，达到{LEVELS[i][0]}标准 {t:.0f} mm")
            break
    near = [th for th in a["threats"] if th["eta"] is not None and th["eta"] <= 30]
    if near:
        th = near[0]
        msg = "强雷暴正在上游集水区" if th["eta"] == 0 else f"强雷暴（{th['dbz']:.0f} dBZ）约 {th['eta']} 分钟后进入上游集水区"
        if th["dbz"] >= 50 or roll >= cfg.y * 0.7 or a["frac_now"] >= 0.1:
            lvl = max(lvl, 2 if (th["dbz"] >= 50 and roll >= cfg.y * 0.5) else 1)
            why.append(msg)
        else:
            note.append(msg)
    later = [th for th in a["threats"] if th["eta"] is not None and 30 < th["eta"] <= 60]
    if later:
        note.append(f"强雷暴约 {later[0]['eta']} 分钟后可能到达上游")
    close = [th for th in a["threats"] if th["eta"] is None and th["dist"] <= 30]
    if close:
        note.append(f"{close[0]['dist']:.0f} km 外有 {close[0]['dbz']:.0f} dBZ 雷暴")
    if saws:
        rain = [w for w in saws if any(k in (w.get("eevent") or "").lower() for k in ("rain", "flood", "thunder", "storm"))]
        for w in rain[:2]:
            lvl = max(lvl, 1)
            why.append(f"SAWS 官方预警：{w.get('headline') or w.get('eevent')}（{w.get('value') or w.get('severity')}，至 {w['expires'][5:16]}）")
        others = [w for w in saws if w not in rain]
        if others:
            note.append("SAWS 其他预警：" + "、".join(sorted({w.get('eevent') or '' for w in others})))
    return lvl, why, note, roll


# ------------------------------------------------------------------ 输出与推送
def report(a, lvl, why, note, color):
    name, desc, c = LEVELS[lvl]
    c, rst = (c, "\033[0m") if color else ("", "")
    age = (datetime.now(timezone.utc) - a["t"]).total_seconds() / 60
    lines = [f"\n{'=' * 64}",
             f" 雷达时次 {a['t'].astimezone(SAST):%H:%M} SAST（{age:.0f} 分钟前，{a['nframes']} 帧）",
             f" {c}■ {name} — {desc}{rst}",
             f" 上游面雨量 过去 30 / 60 分钟：{a['obs30']:.1f} / {a['obs60']:.1f} mm   未来 1 小时估计：{a['fc60']:.1f} mm",
             f" 上游当前平均雨强 {a['mean_now']:.1f} mm/h，近 30 分钟最大 {a['peak30']:.0f} mm/h，最强回波 {a['dbz_now']:.0f} dBZ"]
    for th in a["threats"][:3]:
        mv = f"向 {th['dir']:.0f}° 移动 {th['spd']:.0f} km/h" if th["moving"] else "几乎不动"
        eta = "已在上游" if th["eta"] == 0 else (f"约 {th['eta']} 分钟后到上游" if th["eta"] else "不经过上游")
        lines.append(f"   风暴 #{th['id']}: {th['dbz']:.0f} dBZ，距上游 {th['dist']:.0f} km，{mv}，{eta}")
    for w in why:
        lines.append(f" 依据：{w}")
    for n in note:
        lines.append(f" 关注：{n}")
    lines.append("=" * 64)
    return "\n".join(lines)

def push(topic, title, body, prio):
    try:
        req = urllib.request.Request("https://ntfy.sh/" + urllib.parse.quote(topic), data=body.encode("utf-8"),
                                     headers={**UA, "Title": title.encode("utf-8"), "Priority": str(prio), "Tags": "warning,cloud_with_lightning_and_rain"})
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:
        print(f"  [警告] ntfy 推送失败：{e}")

def log(path, a, lvl, roll):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["radar_time_sast", "level", "obs30", "obs60", "fc60", "roll", "mean_now", "peak30", "dbz_now", "next_storm_eta"])
        eta = next((th["eta"] for th in a["threats"] if th["eta"] is not None), "")
        w.writerow([a["t"].astimezone(SAST).isoformat(timespec="minutes"), lvl, *(round(a[k], 2) for k in ("obs30", "obs60", "fc60")),
                    round(roll, 2), round(a["mean_now"], 2), round(a["peak30"], 1), round(a["dbz_now"], 1), eta])


# ------------------------------------------------------------------ 演示
def demo_data(cfg, step):
    """合成：一个 55 dBZ 雷暴从西南方以 40 km/h 逼近，之后进入上游"""
    t0 = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    n = 300
    frames = []
    for i in range(24):
        t = t0 - timedelta(minutes=3 * (23 - i))
        rain = max(0, step * 6 + i - 30)          # 后期开始下雨
        dbz = np.full(n, np.nan)
        if rain:
            dbz[: min(n, rain * 12)] = 30 + min(25, rain * 2)
        frames.append({"t": t, "dbz": dbz, "s": "", "ns": 1})
    p = move((cfg.clat, cfg.clon), max(0, 25 - step * 6), 225)
    storms = [{"id": 900, "lat": p[0], "lon": p[1], "dbz": 55, "spd": 40, "dir": 45, "area": 40, "n": 6}]
    saws = [{"eevent": "Severe Thunderstorms", "headline": "Yellow Level 2 Warning for Severe Thunderstorms",
             "value": "Warning Level 2", "expires": (datetime.now(SAST) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")}]
    return frames, storms, saws


# ------------------------------------------------------------------ 主程序
def main():
    ap = argparse.ArgumentParser(description="Moreleta Spruit 实时雷达洪水预警")
    ap.add_argument("--lat", type=float, default=-25.7472, help="住所纬度")
    ap.add_argument("--lon", type=float, default=28.3314, help="住所经度")
    ap.add_argument("--clat", type=float, default=-25.785, help="上游集水区中心纬度")
    ap.add_argument("--clon", type=float, default=28.295, help="上游集水区中心经度")
    ap.add_argument("--radius", type=float, default=5, help="上游集水区半径 km")
    ap.add_argument("--y", type=float, default=20, help="黄色：上游 1 小时面雨量 mm")
    ap.add_argument("--o", type=float, default=30, help="橙色：上游 1 小时面雨量 mm")
    ap.add_argument("--r", type=float, default=45, help="红色：上游 1 小时面雨量 mm")
    ap.add_argument("--rate-y", type=float, default=15, help="强降水雨强 mm/h")
    ap.add_argument("--interval", type=int, default=180, help="检查间隔秒（默认 180，不建议低于 120）")
    ap.add_argument("--ntfy", help="ntfy 主题名（手机安装 ntfy App 订阅）")
    ap.add_argument("--notify-level", type=int, default=2, help="达到该等级才推送（1 黄 2 橙 3 红，默认 2）")
    ap.add_argument("--log", default="moreleta_log.csv", help="记录文件（空字符串=不记录）")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--demo", action="store_true")
    cfg = ap.parse_args()

    radar, last, prev, step = Radar(), 0, 0, 0
    color = sys.stdout.isatty()
    if color and os.name == "nt":
        os.system("")   # 让 Windows 终端支持颜色
    print("Moreleta Spruit 实时雷达预警已启动，按 Ctrl+C 停止。")
    while True:
        try:
            if cfg.demo:
                frames, storms, saws = demo_data(cfg, step)
                err = None
                step += 1
            else:
                frames, storms = radar.fetch(cfg)
                saws, err = saws_warnings(cfg)
            a = analyse(frames, storms, cfg)
            lvl, why, note, roll = decide(a, saws, cfg)
            if err:
                note.append(err)
            print(report(a, lvl, why, note, color))
            age = (datetime.now(timezone.utc) - a["t"]).total_seconds() / 60
            if age > 20 and not cfg.demo:
                print("  [注意] 雷达数据已超过 20 分钟没有更新，雷达或其服务器可能暂时停机。")
            if cfg.log:
                log(cfg.log, a, lvl, roll)
            # 防误报：升级需连续两次检查都达到（红色立即）；回到绿色才发解除
            confirmed = lvl == 3 or lvl <= prev
            prev = lvl
            if confirmed and lvl > last and lvl >= cfg.notify_level:
                if cfg.ntfy:
                    push(cfg.ntfy, f"Moreleta: {LEVELS[lvl][0]}预警", f"{LEVELS[lvl][1]}\n" + "\n".join(why), min(5, 2 + lvl))
                print(f"  >>> 已发出{LEVELS[lvl][0]}预警通知" + ("" if cfg.ntfy else "（未设置 --ntfy，仅在此显示）") + "\a")
                last = lvl
            elif lvl == 0 and last >= cfg.notify_level:
                if cfg.ntfy:
                    push(cfg.ntfy, "Moreleta: 预警解除", "上游降雨已减弱", 2)
                print("  >>> 预警解除")
                last = 0
            elif lvl < last:
                last = lvl
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(f"[错误] {e}（{cfg.interval} 秒后重试）")
        if cfg.once or (cfg.demo and step >= 5):
            break
        try:
            time.sleep(5 if cfg.demo else cfg.interval)
        except KeyboardInterrupt:
            break
    print("已停止。")

if __name__ == "__main__":
    main()
