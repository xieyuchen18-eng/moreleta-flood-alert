#!/usr/bin/env python3
"""自我校正：用日志检验预报、用你记下的水情校准预警标准，结果写到 calib.json，网页读取后自动应用。

1. 雨量系数：卫星降水常低估局地暴雨。优先用家里雨量计读数对比卫星；没有时用 Lekwena 雷达对比卫星。
2. 模式权重：把每小时记下的 6 个模式 0–6 小时预报和事后实况（卫星 × 雨量系数）对比，
   算出各模式的平均误差和命中率，误差小的权重高；再算出整体偏多 / 偏少的倍数。集合预报概率也做可靠性校正。
3. 预警门槛：对照你记下的"涨水 / 没涨"和当时上游 30 分钟、1 小时雨量，找出这条沟真正的涨水门槛。
   至少 2 次涨水记录才给出门槛；"下过雨但没涨"的记录也有用，可以避免门槛定得太低。

用法：python calibrate.py <index.html> <logs 分支目录>
"""
import csv, glob, json, math, os, sys
from datetime import datetime, timedelta, timezone
from statistics import median

SAST = timezone(timedelta(hours=2))
RISE = {"明显涨水", "水到最高", "漫过岸边或路面"}
OVER = {"漫过岸边或路面"}
QUIET = {"没水 / 干沟", "有细流"}
LBL = {"没水 / 干沟": "无水（干涸）", "有细流": "细流", "明显涨水": "明显上涨", "水到最高": "达到峰值", "漫过岸边或路面": "漫过岸边或路面", "开始退水": "开始回落"}
sys.path.insert(0, os.path.dirname(__file__))
from log_weather import read_config


def fl(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_csv(pattern):
    rows = []
    for fn in sorted(glob.glob(pattern)):
        r = list(csv.DictReader(open(fn, encoding="utf-8-sig")))
        rows += r
    return rows


def _episodes(times, gap_h=2):
    """把时次按间隔 > gap_h 小时切成若干次过程，返回每次过程的时次列表"""
    eps = []
    for t in times:
        if eps and t - eps[-1][-1] <= timedelta(hours=gap_h):
            eps[-1].append(t)
        else:
            eps.append([t])
    return eps


def nowcast_check(logs, T, F):
    """外推检验（用日志近似重建）：在 t 时刻按"前 30 分钟趋势"外推未来 30 / 60 分钟上游雨量，和事后实况比。
    外推 30 分钟 = 当前 30 分钟雨量 + 最近 30 分钟的增量（只取增加部分，模仿雷暴增强时外推偏多的情形）；
    外推 60 分钟 = 2 × 外推 30 分钟。只统计外推 ≥ 2 mm 的时次。
    实况 / 外推 < 1 表示外推系统性偏多（雷暴衰减）。只有 ≥10 次降雨过程时才给出 decay，仅供网页参考，
    且 decay 下限 0.7（不让预警明显变迟钝）。"""
    cases = []
    for x in logs:
        t = x["t"]
        p = T.get(t - timedelta(minutes=30))
        a30, a60 = T.get(t + timedelta(minutes=30)), T.get(t + timedelta(minutes=60))
        if p is None or a30 is None or a60 is None:
            continue
        f30 = (x["o30"] + max(0.0, x["o30"] - p["o30"])) * F
        if f30 < 2:
            continue
        obs60 = (a30["o30"] + a60["o30"]) * F
        cases.append((t, f30, a30["o30"] * F, 2 * f30, obs60))
    eps = _episodes([c[0] for c in cases])
    res = {"n_cases": len(cases), "n_episodes": len(eps), "ratio30": None, "ratio60": None, "decay": None,
           "note": "用日志里的前后时次近似重建外推；≥10 次降雨过程后给出衰减系数"}
    if cases:
        res["ratio30"] = round(sum(c[2] for c in cases) / sum(c[1] for c in cases), 2)
        res["ratio60"] = round(sum(c[4] for c in cases) / sum(c[3] for c in cases), 2)
        big = [c for c in cases if c[1] >= 5]
        res["n_big"] = len(big)
        res["ratio30_big"] = round(sum(c[2] for c in big) / sum(c[1] for c in big), 2) if big else None
        if len(eps) >= 10:
            # 每次过程先取中位数再取中位数，防止一场大雷暴主导
            per = [median([c[2] / c[1] for c in cases if c[0] in set(e)]) for e in eps]
            res["decay"] = round(min(1.0, max(0.7, median(per))), 2)
    return res


def lightning_precursor(logs, T, F):
    """闪电先兆：闪电首次进入上游 ≤15 / ≤30 km（此前 2 小时没有）后 30–60 分钟内，上游 30 分钟雨量 ≥5 / ≥12 mm 的条件概率。
    样本 ≥20 次后 enough=True，网页才显示"按过去 N 次，类似情况 X% 会下大雨"。"""
    out = {"min_n": 20}
    for R in (15, 30):
        onsets, last = [], None
        for x in logs:
            if x["ld"] is not None and x["ld"] <= R:
                if last is None or x["t"] - last > timedelta(hours=2):
                    onsets.append(x["t"])
                last = x["t"]
        ev = []
        for t in onsets:
            fut = [T.get(t + timedelta(minutes=m)) for m in (30, 40, 50, 60)]
            fut = [f for f in fut if f is not None]
            if len(fut) < 3:
                continue
            ev.append(max(f["o30"] for f in fut) * F)
        n = len(ev)
        out[f"r{R}"] = {"n": n, "n5": sum(v >= 5 for v in ev), "n12": sum(v >= 12 for v in ev),
                        "p5": round(sum(v >= 5 for v in ev) / n, 2) if n else None,
                        "p12": round(sum(v >= 12 for v in ev) / n, 2) if n else None,
                        "enough": n >= 20,
                        "last": onsets[-1].strftime("%Y-%m-%d %H:%M") if onsets else None}
    return out


def main(index_html, root):
    C = read_config(index_html)
    now = datetime.now(SAST)
    logs = []
    for r in load_csv(os.path.join(root, "logs", "*.csv")):
        try:
            t = datetime.strptime(r["时间(南非)"], "%Y-%m-%d %H:%M").replace(tzinfo=SAST)
        except Exception:
            continue
        logs.append({"t": t, "sat": fl(r.get("上游平均雨强mm/h")) or 0.0, "rad": fl(r.get("雷达上游平均雨强mm/h")),
                     "nrad": fl(r.get("雷达帧数")) or 0, "o30": fl(r.get("上游30分钟雨量mm")) or 0.0,
                     "ld": fl(r.get("最近闪电距上游km")), "li15": fl(r.get("15km内闪电面积km2")) or 0.0})
    logs.sort(key=lambda x: x["t"])
    T = {x["t"]: x for x in logs}
    obs_file = os.path.join(root, "obs", "observations.json")
    obs = []
    if os.path.exists(obs_file):
        try:
            d = json.load(open(obs_file, encoding="utf-8"))
            dead = set(d.get("deleted", []))
            obs = [o for o in d.get("records", []) if o.get("id") not in dead]
        except Exception as ex:
            print("水情记录读取失败：", ex)
    for o in obs:
        try:
            o["_t"] = datetime.fromisoformat(o["time"].replace(" ", "T")).replace(tzinfo=SAST)
        except Exception:
            o["_t"] = None
    obs = [o for o in obs if o["_t"]]

    window = lambda a, b: [x for x in logs if a < x["t"] <= b]
    out = {"updated": now.strftime("%Y-%m-%d %H:%M"), "n_log_rows": len(logs), "n_obs": len(obs),
           "log_from": logs[0]["t"].strftime("%Y-%m-%d") if logs else None}

    # ---------------- 1. 雨量系数
    both = [x for x in logs if x["rad"] is not None and x["nrad"] > 0 and max(x["sat"], x["rad"]) >= 1]
    rad_f = None
    # 雷达离这里约 150 km，弱雨常看不到；只有雷达自己也测到足够的雨（≥1 mm/h 至少 6 个时次）才用来校正卫星
    if len(both) >= 12 and sum(x["rad"] >= 1 for x in both) >= 6:
        rad_f = sum(x["rad"] for x in both) / max(0.1, sum(x["sat"] for x in both))
    g = []
    for o in obs:
        gr = fl(o.get("rain"))
        if gr is None or gr <= 0:
            continue
        rows = window(o["_t"] - timedelta(hours=12), o["_t"])
        if len(rows) < 36:
            continue
        s = sum(x["sat"] for x in rows) / 6
        if s >= 1:
            g.append(gr / s)
    if len(g) >= 2:
        rf = {"value": median(g), "source": "家里雨量计", "n": len(g)}
    elif rad_f is not None:
        rf = {"value": rad_f, "source": "雷达", "n": len(both)}
    else:
        rf = {"value": 1.0, "source": "数据不足", "n": 0}
    rf["value"] = round(min(3.0, max(0.7, rf["value"])), 2)   # 往小修正最多 30%，避免漏报
    rf["radar_vs_sat"] = round(rad_f, 2) if rad_f is not None else None
    rf["n_radar_rows"] = len(both)
    out["rain_factor"] = rf
    F = rf["value"]

    # ---------------- 1b. 卫星"小雨"可信度：用附近机场观测（METAR）检验
    #   卫星在机场位置显示 1 或 3 mm/h 的小雨时，机场实际有没有下雨？命中率太低就把这一档当成假雨过滤掉。
    met = []
    for r in load_csv(os.path.join(root, "metar", "*.csv")):
        pr, sc, s5 = r.get("降水"), fl(r.get("卫星站点雨强mm/h")), fl(r.get("卫星5km内最大雨强mm/h"))
        try:
            t = datetime.strptime(r["时间(南非)"], "%Y-%m-%d %H:%M").replace(tzinfo=SAST)
        except Exception:
            continue
        if pr in ("0", "1") and sc is not None and t >= now - timedelta(days=60):
            met.append((int(pr), sc, s5 if s5 is not None else sc))
    lr = {"n": len(met), "cut": 0}
    for v, key in ((1, "c1"), (3, "c3"), (5.5, "c5")):
        sel = [p for p, sc, _ in met if (sc == v if v < 5 else sc >= v)]
        lr[key] = {"n": len(sel), "hit": round(sum(sel) / len(sel), 2) if sel else None}
    rain_obs = [s5 for p, _, s5 in met if p == 1]
    lr["n_metar_rain"] = len(rain_obs)
    lr["sat_miss"] = round(sum(s5 == 0 for s5 in rain_obs) / len(rain_obs), 2) if rain_obs else None
    if lr["c1"]["n"] >= 20 and lr["c1"]["hit"] < 0.25:
        lr["cut"] = 2
        if lr["c3"]["n"] >= 20 and lr["c3"]["hit"] < 0.25:
            lr["cut"] = 4
    out["light_rain"] = lr

    # ---------------- 2. 模式检验与权重（最近 45 天）
    fc = load_csv(os.path.join(root, "fc", "*.csv"))
    last_t = logs[-1]["t"] if logs else now
    blocks = {}
    for r in fc:
        try:
            I = datetime.strptime(r["发布时间(南非)"], "%Y-%m-%d %H:%M").replace(tzinfo=SAST)
        except Exception:
            continue
        if I + timedelta(hours=6) > last_t or I < now - timedelta(days=45):
            continue
        if I not in blocks:
            rows = window(I, I + timedelta(hours=6))
            if len(rows) < 30:
                blocks[I] = None
                continue
            blocks[I] = {"obs": sum(x["sat"] for x in rows) / 6 * (36 / len(rows)) * F, "fc": {}, "day": I.strftime("%Y-%m-%d")}
        if blocks[I] is None:
            continue
        if r["模式"].startswith("集合预报"):
            blocks[I]["p1"] = fl(r.get("P≥1mm 0-6h %"))
        else:
            v = fl(r.get("0-6h mm"))
            if v is not None:
                blocks[I]["fc"][r["模式"]] = v
    B = [b for b in blocks.values() if b and b["fc"]]
    names = sorted({m for b in B for m in b["fc"]})
    rain_blocks = [b for b in B if b["obs"] >= 1 or max(b["fc"].values()) >= 1]
    models = {}
    for m in names:
        pairs = [(b["fc"][m], b["obs"]) for b in B if m in b["fc"]]
        rp = [(f, o) for b in rain_blocks for f, o in [(b["fc"].get(m), b["obs"])] if f is not None]
        hit = sum(f >= 1 and o >= 1 for f, o in pairs); miss = sum(f < 1 and o >= 1 for f, o in pairs)
        fa = sum(f >= 1 and o < 1 for f, o in pairs)
        mae = sum(abs(f - o) for f, o in rp) / len(rp) if rp else None
        models[m] = {"n": len(pairs), "n_rain": len(rp), "mae": round(mae, 2) if mae is not None else None,
                     "bias": round(sum(f - o for f, o in rp) / len(rp), 2) if rp else None,
                     "hit": hit, "miss": miss, "false": fa,
                     "csi": round(hit / (hit + miss + fa), 2) if hit + miss + fa else None}
    enough = len(rain_blocks) >= 10
    n_days = len({b["day"] for b in rain_blocks})
    if enough:
        raw = {m: 1 / (v["mae"] + 0.3) * (0.5 + (v["csi"] or 0)) for m, v in models.items() if v["mae"] is not None}
        mw = sum(raw.values()) / len(raw)
        for m in models:
            models[m]["w"] = round(raw.get(m, mw) / mw, 2)

        def wmed(fcd):
            it = sorted((v, models[m]["w"]) for m, v in fcd.items())
            tot, acc = sum(w for _, w in it), 0
            for v, w in it:
                acc += w
                if acc >= tot / 2:
                    return v
            return it[-1][0]
        so, sf = sum(b["obs"] for b in rain_blocks), sum(wmed(b["fc"]) for b in rain_blocks)
        # 实况来自卫星（对雷暴可能高估），且逐小时的检验时段互相重叠；有雨日满 15 天前把修正限制在 0.7–1.5
        lo_b, hi_b = (0.3, 2.5) if n_days >= 15 else (0.7, 1.5)
        mb = round(min(hi_b, max(lo_b, so / sf)), 2) if sf > 0.5 else 1.0
    else:
        for m in models:
            models[m]["w"] = 1.0
        mb = 1.0
    rel = []
    pb = [b for b in B if b.get("p1") is not None]
    for lo_, hi_ in ((0, 20), (20, 50), (50, 80), (80, 101)):
        bb = [b for b in pb if lo_ <= b["p1"] < hi_]
        if bb:
            rel.append({"from": lo_, "to": min(hi_, 100), "n": len(bb), "forecast": round(sum(b["p1"] for b in bb) / len(bb)),
                        "observed": round(100 * sum(b["obs"] >= 1 for b in bb) / len(bb))})
    out["models"] = {"enough": enough, "n_blocks": len(B), "n_rain_blocks": len(rain_blocks), "n_rain_days": n_days, "bias_factor": mb,
                     "per_model": models, "ens_reliability": rel}

    # ---------------- 3. 水情 → 预警门槛
    def rain_around(t):
        rows = window(t - timedelta(hours=3), t + timedelta(minutes=10))
        if len(rows) < 12:
            return None
        rates = [(x["t"], x["sat"] * F) for x in rows]
        roll = lambda k: max(sum(r for _, r in rates[i:i + k]) / 6 for i in range(max(1, len(rates) - k + 1)))
        peak_t = max(rates, key=lambda x: x[1])[0] if max(r for _, r in rates) > 0 else None
        return {"max30": round(roll(3), 1), "max60": round(roll(6), 1), "peak_t": peak_t}
    ev = []
    for o in obs:
        st = o.get("state", "")
        if st not in RISE and st not in QUIET:
            continue
        r = rain_around(o["_t"])
        if r is None:
            continue
        ev.append({"time": o["_t"].strftime("%Y-%m-%d %H:%M"), "state": st, "max30": r["max30"], "max60": r["max60"],
                   "lag": round((o["_t"] - r["peak_t"]).total_seconds() / 60) if r["peak_t"] and st in RISE else None,
                   "_rise": st in RISE, "_over": st in OVER})
    rise, over = [e for e in ev if e["_rise"]], [e for e in ev if e["_over"]]
    quiet = [e for e in ev if not e["_rise"] and e["max30"] >= 2]
    # 门槛学习：
    #   涨水记录 → 门槛上限 U（这么多雨就会涨），可以把门槛往下调；
    #   "下了雨但没涨"记录 → 门槛下限 L（这么多雨也没涨），可以把门槛往上调。安全上限：没有任何涨水记录时最多 +20%，
    #   有涨水记录后最多 +50%。这是防漏报的底线，不要放宽。
    #   只有一次记录也会用上，但调整幅度受上面的限制；以后记录越多越准。
    th, basis = None, []
    cap = 1.5 if rise else 1.2
    def learn(key, dflt, lo_):
        U = min([e[key] for e in rise] or [None]) if rise else None
        L = max([e[key] for e in quiet] or [None]) if quiet else None
        v = dflt
        if L is not None and L * 1.1 > dflt:
            v = min(L * 1.1, dflt * cap)
        if U is not None:
            if len(rise) >= 2 or U * 0.85 < v:
                v = min(v, U * 0.85) if L is None or L >= U else min(v, (L + U) / 2)
        return round(max(lo_, v), 1), L, U
    if rise or quiet:
        y30, L30, U30 = learn("max30", C["y30"], 4)
        y, L60, U60 = learn("max60", C["y"], 6)
        if over:
            o30 = max(y30 * 1.2, min(e["max30"] for e in over) * 0.85); o = max(y * 1.2, min(e["max60"] for e in over) * 0.85)
        else:
            o30, o = max(C["o30"] if y30 >= C["y30"] else 0, y30 * C["o30"] / C["y30"]), max(C["o"] if y >= C["y"] else 0, y * C["o"] / C["y"])
        r30, r = max(o30 * C["r30"] / C["o30"], o30 + 5), max(o * C["r"] / C["o"], o + 8)
        cand = {"y30": y30, "o30": round(o30, 1), "r30": round(r30, 1), "y": y, "o": round(o, 1), "r": round(r, 1)}
        if any(abs(cand[k] - C[k]) >= 0.5 for k in cand):
            th = cand
        if L60 is not None:
            q = max(quiet, key=lambda e: e["max60"])
            basis.append(f"{q['time']} 上游卫星估计 1 小时最大 {q['max60']} mm、30 分钟 {q['max30']} mm，水情记录为「{LBL.get(q['state'], q['state'])}」")
        if U60 is not None:
            q = min(rise, key=lambda e: e["max60"])
            basis.append(f"{q['time']} 上游 1 小时 {q['max60']} mm、30 分钟 {q['max30']} mm，水情记录为「{LBL.get(q['state'], q['state'])}」")
    lags = [e["lag"] for e in rise if e["lag"] is not None and 0 <= e["lag"] <= 240]
    out["thresholds"] = th
    out["threshold_evidence"] = {"n_rise": len(rise), "n_over": len(over), "n_quiet": len(quiet), "basis": basis,
                                 "lag_min": round(median(lags)) if lags else None}
    out["events"] = [{k: v for k, v in e.items() if not k.startswith("_")} for e in ev][-30:]
    out["nowcast"] = nowcast_check(logs, T, F)
    out["lightning"] = lightning_precursor(logs, T, F)

    json.dump(out, open(os.path.join(root, "calib.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"外推检验：{out['nowcast']['n_cases']} 个时次 / {out['nowcast']['n_episodes']} 次过程；"
          f"闪电先兆：15 km {out['lightning']['r15']['n']} 次，30 km {out['lightning']['r30']['n']} 次")
    print(f"校正：雨量系数 {F}（{rf['source']}），小雨过滤 <{lr['cut']} mm/h（机场样本 {lr['n']}），检验块 {len(B)}（有雨 {len(rain_blocks)}），水情事件 {len(ev)}，门槛 {'有' if th else '无'}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
