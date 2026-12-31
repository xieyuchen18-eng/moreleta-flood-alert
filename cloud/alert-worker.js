// 溪流洪水预警 · 云端报警（Cloudflare Worker，免费版即可）
// 每 10 分钟检查一次上游雨量和雷暴单体，达到等级时通过 ntfy 推送到手机。网页关闭、电脑关机时照常工作。
//
// 需要的变量（Settings → Variables and Secrets）：
//   NTFY_TOPIC  必填，ntfy 主题名（相当于密码，请勿公开）
//   MIN_LEVEL   选填，开始推送的等级：1 黄（默认）、2 橙、3 红
//   NTFY_TOKEN  选填，ntfy 账号的访问令牌；仅在测试返回 429（公共额度用尽）时需要
// 定时触发（Settings → Triggers → Cron Triggers）：*/10 * * * *
// 检查方法：打开 Worker 网址看当前状态；打开 网址/test?key=主题名 发送测试推送。

const LAT = -25.7488, LON = 28.3358, CLAT = -25.7660, CLON = 28.3317;
const BASE = {y30: 12, o30: 20, r30: 30, y: 20, o: 30, r: 45}, WET24 = 25;
const PAGE = "https://xieyuchen18-eng.github.io/moreleta-flood-alert/";
const RAW = "https://raw.githubusercontent.com/xieyuchen18-eng/moreleta-flood-alert/logs/";
const EUM = "https://view.eumetsat.int/geoserver/";
const RING = [[-25.74409,28.32808],[-25.74424,28.32996],[-25.74455,28.32996],[-25.7447,28.33065],[-25.74532,28.33117],[-25.74532,28.33168],[-25.74563,28.33168],[-25.74563,28.33288],[-25.74656,28.33305],[-25.74702,28.33271],[-25.74795,28.33391],[-25.74841,28.33408],[-25.74811,28.33511],[-25.74749,28.3358],[-25.7478,28.3358],[-25.74826,28.33649],[-25.74903,28.33649],[-25.74903,28.337],[-25.74981,28.33735],[-25.74965,28.33803],[-25.74996,28.33889],[-25.75274,28.33941],[-25.75414,28.33872],[-25.75444,28.33941],[-25.75522,28.33958],[-25.75553,28.34095],[-25.75645,28.34129],[-25.75707,28.34215],[-25.75707,28.34301],[-25.75738,28.34301],[-25.75723,28.34387],[-25.75584,28.34387],[-25.75553,28.34473],[-25.75522,28.34473],[-25.75522,28.34524],[-25.75475,28.34558],[-25.75506,28.34644],[-25.75584,28.34644],[-25.75615,28.34696],[-25.75707,28.34713],[-25.75723,28.34782],[-25.75831,28.34764],[-25.75877,28.34799],[-25.75939,28.34696],[-25.76063,28.34696],[-25.76109,28.34593],[-25.76156,28.3461],[-25.76171,28.34576],[-25.76264,28.34576],[-25.76264,28.3461],[-25.7631,28.34627],[-25.7631,28.34593],[-25.76388,28.34593],[-25.76465,28.3449],[-25.76511,28.3449],[-25.76558,28.34541],[-25.76573,28.34679],[-25.76619,28.3473],[-25.76619,28.34833],[-25.76666,28.34867],[-25.76728,28.35056],[-25.76774,28.35056],[-25.76836,28.35159],[-25.76913,28.35125],[-25.77037,28.35125],[-25.77068,28.35108],[-25.77052,28.35056],[-25.77099,28.35039],[-25.77176,28.35176],[-25.77269,28.35194],[-25.773,28.35176],[-25.773,28.35056],[-25.77331,28.35056],[-25.77315,28.34988],[-25.77377,28.34885],[-25.77485,28.34885],[-25.77501,28.3485],[-25.77593,28.34867],[-25.77655,28.34782],[-25.77841,28.34782],[-25.77856,28.3473],[-25.7798,28.3473],[-25.78073,28.3461],[-25.78134,28.34593],[-25.7815,28.34558],[-25.78212,28.34558],[-25.78227,28.34507],[-25.7832,28.34524],[-25.78366,28.34455],[-25.78444,28.34455],[-25.7849,28.3449],[-25.78552,28.34473],[-25.78552,28.34438],[-25.7866,28.34318],[-25.7866,28.34215],[-25.78706,28.34181],[-25.78675,28.34009],[-25.78737,28.33838],[-25.78876,28.337],[-25.78954,28.33683],[-25.78984,28.33597],[-25.79031,28.33597],[-25.79,28.33546],[-25.78907,28.33546],[-25.78892,28.33494],[-25.78768,28.3346],[-25.78768,28.33357],[-25.78737,28.3334],[-25.78737,28.33254],[-25.78691,28.33134],[-25.7866,28.33099],[-25.78598,28.33117],[-25.78536,28.33082],[-25.78536,28.32859],[-25.78382,28.32842],[-25.78304,28.32876],[-25.78289,28.32842],[-25.78227,28.32825],[-25.78026,28.32842],[-25.7798,28.3279],[-25.77995,28.32653],[-25.77918,28.32636],[-25.77856,28.32533],[-25.77856,28.32481],[-25.7781,28.32447],[-25.7781,28.32224],[-25.77763,28.3219],[-25.7781,28.32035],[-25.77779,28.31949],[-25.77794,28.31915],[-25.77748,28.31863],[-25.7764,28.31966],[-25.77284,28.31949],[-25.77222,28.31915],[-25.77238,28.31846],[-25.77222,28.31726],[-25.77191,28.31692],[-25.77191,28.31469],[-25.77068,28.31348],[-25.77006,28.31348],[-25.76836,28.3152],[-25.76697,28.31486],[-25.76635,28.31572],[-25.76604,28.31572],[-25.76527,28.31554],[-25.7648,28.31503],[-25.76465,28.31554],[-25.76372,28.31554],[-25.76326,28.31623],[-25.76233,28.31537],[-25.76171,28.31589],[-25.76032,28.31537],[-25.76032,28.31589],[-25.7597,28.3164],[-25.75785,28.31486],[-25.75723,28.31537],[-25.75661,28.31503],[-25.75537,28.31537],[-25.75553,28.31434],[-25.75506,28.31383],[-25.75414,28.31366],[-25.75398,28.31314],[-25.75305,28.31331],[-25.7529,28.31297],[-25.75228,28.3128],[-25.75213,28.31211],[-25.75151,28.31211],[-25.75089,28.3116],[-25.75027,28.3128],[-25.74811,28.31331],[-25.74795,28.31469],[-25.74826,28.31589],[-25.74795,28.31606],[-25.74795,28.31709],[-25.74826,28.31829],[-25.74795,28.31863],[-25.74795,28.3219],[-25.74718,28.32602],[-25.74625,28.32739],[-25.74424,28.32808]];   // 上游汇水区边界（与网页一致）
const NAMES = ["绿色", "黄色预警", "橙色预警", "红色预警"];
const ADVICE = ["", "溪流可能上涨，请留意。", "溪流可能短时漫溢，请远离岸边及低洼路段。", "溪流极可能漫溢，请立即远离岸边及低洼处！"];
const M10 = 600000, rad = d => d * Math.PI / 180;
const hhmm = t => new Date(t + 7200000).toISOString().slice(11, 16);          // 南非时间
const tSA = s => new Date(s.replace(" ", "T") + (s.length > 16 ? "" : ":00") + "+02:00").getTime();
const DIRS = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"], dirName = b => DIRS[Math.floor(((b + 22.5) % 360) / 45)];

const get = async (u, ms = 20000, o = {}) => fetch(u, {...o, signal: AbortSignal.timeout(ms)});
const json = async u => { try { const r = await get(u); return r.ok ? await r.json() : null; } catch (e) { return null; } };

// ---------- 卫星降水原始数值（GeoTIFF）
const M = 14, S0 = Math.min(...RING.map(p => p[0])) - .01, N0 = Math.max(...RING.map(p => p[0])) + .01,
  W0 = Math.min(...RING.map(p => p[1])) - .01, E0 = Math.max(...RING.map(p => p[1])) + .01;
function inPoly(la, lo) { let c = false; for (let i = 0, j = RING.length - 1; i < RING.length; j = i++) { const [yi, xi] = RING[i], [yj, xj] = RING[j];
  if ((yi > la) !== (yj > la) && lo < (xj - xi) * (la - yi) / (yj - yi) + xi) c = !c; } return c; }
let CELLS = null;
const cells = () => CELLS || (CELLS = Array.from({length: M * M}, (_, i) => i).filter(i =>
  inPoly(N0 - (Math.floor(i / M) + .5) / M * (N0 - S0), W0 + (i % M + .5) / M * (E0 - W0))));
export function band0(buf) { const d = new DataView(buf), le = d.getUint16(0) === 0x4949, u16 = o => d.getUint16(o, le), u32 = o => d.getUint32(o, le), ifd = u32(4), T = {};
  for (let i = 0, n = u16(ifd); i < n; i++) { const e = ifd + 2 + i * 12, ty = u16(e + 2), c = u32(e + 4), size = (ty === 3 ? 2 : 4) * c, off = size <= 4 ? e + 8 : u32(e + 8);
    if (ty === 3 || ty === 4) T[u16(e)] = Array.from({length: Math.min(c, 64)}, (_, k) => ty === 3 ? u16(off + 2 * k) : u32(off + 4 * k)); }
  const W = T[256][0], H = T[257][0], by = T[258][0] / 8, spp = (T[277] || [1])[0], til = !!T[324], tw = til ? T[322][0] : W, th = til ? T[323][0] : (T[278] || [H])[0], out = new Float32Array(W * H);
  if ((T[259] || [1])[0] !== 1 || (T[339] || [1])[0] !== 3) throw new Error("GeoTIFF 格式已改变");
  (T[324] || T[273]).forEach((o, k) => { const nx = Math.ceil(W / tw), x0 = til ? (k % nx) * tw : 0, y0 = til ? Math.floor(k / nx) * th : k * th;
    for (let y = 0; y < th && y0 + y < H; y++) for (let x = 0; x < tw && x0 + x < W; x++) { const q = o + (y * tw + x) * spp * by; out[(y0 + y) * W + x0 + x] = by === 8 ? d.getFloat64(q, le) : d.getFloat32(q, le); } });
  return out; }
async function rainAt(t) { try {
  const r = await get(`${EUM}mtg_fd/ows?service=WCS&version=1.0.0&request=GetCoverage&coverage=mtg_fd:h40b&crs=EPSG:4326&bbox=${W0},${S0},${E0},${N0}&width=${M}&height=${M}&format=GeoTIFF&time=${new Date(t).toISOString()}`);
  if (!r.ok || !/tiff/.test(r.headers.get("content-type") || "")) return null;
  const v = band0(await r.arrayBuffer()), c = cells(); let s = 0; for (const i of c) s += Math.max(0, v[i]); return {t, mean: s / c.length}; } catch (e) { return null; } }

// ---------- 卫星识别的雷暴单体（RDT）：推算到当前位置，判断几分钟后进入上游
async function stormCells(now) {
  const q = `time >= '${new Date(now - 75 * 60000).toISOString().slice(0, 19)}Z' AND BBOX(the_geom,${LAT - 1.6},${LON - 1.8},${LAT + 1.6},${LON + 1.8})`;
  const j = await json(`${EUM}msg_fes/ows?service=WFS&version=2.0.0&request=GetFeature&typeNames=msg_fes:rdt&outputFormat=application/json&CQL_FILTER=${encodeURIComponent(q)}`);
  const fs = j?.features || []; if (!fs.length) return [];
  const last = fs.map(f => f.properties.time).sort().at(-1), kx = 111.32 * Math.cos(rad(CLAT)), age = (now - new Date(last)) / 3600000;
  return fs.filter(f => f.properties.time === last).map(f => { const p = f.properties, [lo, la] = p.point.coordinates, sp = p.MvtSpeed >= 3 && p.MvtSpeed <= 100 ? p.MvtSpeed : 0, a = rad(p.MvtDirecti || 0);
    const vx = sp * Math.sin(a), vy = sp * Math.cos(a), x = (lo - CLON) * kx + vx * age, y = (la - CLAT) * 111 + vy * age, d = Math.hypot(x, y), g = f.geometry?.coordinates?.[0]?.[0] || [];
    let ar = 0; for (let i = 0, k = g.length - 1; i < g.length; k = i++) ar += g[k][0] * kx * g[i][1] * 111 - g[i][0] * kx * g[k][1] * 111;
    const reach = 3 + Math.sqrt(Math.max(Math.abs(ar) / 2, 1) / Math.PI); let eta = null;
    if (d <= reach) eta = 0; else if (sp) { const al = -(x * vx + y * vy) / sp, mi = Math.abs(x * vy - y * vx) / sp; if (al > 0 && mi <= reach) eta = Math.round(Math.max(0, al - Math.sqrt(reach * reach - mi * mi)) / sp * 60); }
    return {d, eta, dir: dirName((Math.atan2(x, y) * 180 / Math.PI + 360) % 360), bt: p.BTmin, crr: p.CRainRate, strong: /Growing|Mature/.test(p.PhaseLife) && (p.CRainRate >= 10 || p.BTmin <= -55)}; }); }

// ---------- 判断等级（规则与网页一致；云端没有雨区外推，用"最新雨强再持续 30 分钟"代替）
export async function check(now = Date.now()) {
  const top = Math.floor(now / M10) * M10 - M10;
  const [frames, cal, radar, om, storms] = await Promise.all([
    Promise.all(Array.from({length: 10}, (_, i) => rainAt(top - i * M10))), json(RAW + "calib.json"), json(RAW + "radar_now.json"),
    json(`https://api.open-meteo.com/v1/forecast?latitude=${CLAT}&longitude=${CLON}&hourly=precipitation&past_hours=24&forecast_hours=1&timezone=GMT`), stormCells(now)]);
  const fr = frames.filter(Boolean), F = cal?.rain_factor?.value ?? 1, why = []; let lvl = 0;
  const T = {...BASE}, cap = (cal?.threshold_evidence?.n_rise || 0) > 0 ? 1.5 : 1.2;
  if (cal?.thresholds) for (const k in T) if (cal.thresholds[k] > 0) T[k] = Math.min(cal.thresholds[k], BASE[k] * cap);
  const past24 = om?.hourly ? om.hourly.precipitation.slice(0, 24).reduce((s, v) => s + (v || 0), 0) : null, f = past24 >= WET24 ? .85 : 1;
  const t0 = fr[0]?.t ?? null, age = t0 ? Math.round((now - t0) / 60000) : null, ok = age != null && age <= 70;
  const acc = m => { const w = fr.filter(x => x.t > t0 - m * 60000); return w.length ? w.reduce((s, x) => s + x.mean, 0) / w.length * F * m / 60 : 0; };   // 缺帧时按平均雨强折算
  const o30 = ok ? acc(30) : 0, o60 = ok ? acc(60) : 0, p30 = ok ? fr[0].mean * F * .5 : 0;
  const R = radar?.frame && /ok|ended|quiet/.test(radar.status) && now - tSA(radar.frame) <= 15 * 60000 ? radar : null;
  const r30 = Math.max(o30, p30, R?.r30 ?? 0), r60 = Math.max(o60, o30 + p30, R?.r60 ?? 0);
  for (const [i, a, b] of [[3, T.r30, T.r], [2, T.o30, T.o], [1, T.y30, T.y]]) {
    if (r30 >= a * f) { lvl = i; why.push(`上游 30 分钟雨量约 ${r30.toFixed(1)} mm（标准 ${(a * f).toFixed(0)} mm）`); break; }
    if (r60 >= b * f) { lvl = i; why.push(`上游 1 小时雨量约 ${r60.toFixed(1)} mm（标准 ${(b * f).toFixed(0)} mm）`); break; } }
  const near = xs => xs.filter(c => c.eta != null && c.eta <= 30).sort((a, b) => a.eta - b.eta)[0];
  const rs = near((R?.storms || []).filter(c => c.dbz >= 45)), ss = near(storms.filter(c => c.strong));
  if (rs) { lvl = Math.max(lvl, rs.dbz >= 52 && rs.eta <= 20 ? 2 : 1); why.push(`雷达：${Math.round(rs.dbz)} dBZ 强雷暴${rs.eta ? `约 ${rs.eta} 分钟后进入上游` : "已位于上游"}`); }
  if (ss) { lvl = Math.max(lvl, 1); why.push(`卫星识别的强雷暴单体（云顶 ${Math.round(ss.bt)}°C）${ss.eta ? `位于${ss.dir}方 ${Math.round(ss.d)} km，约 ${ss.eta} 分钟后进入上游` : "已位于上游"}`); }
  if (lvl && f < 1) why.push(`前 24 小时已降雨约 ${past24.toFixed(0)} mm，土壤偏湿`);
  return {lvl, why, ok, satellite: t0 ? hhmm(t0) : null, ageMin: age, o30: +o30.toFixed(1), o60: +o60.toFixed(1), storms: storms.length, thresholds: T, calib: cal?.updated ?? null}; }

// ---------- 推送。已发消息保存在 ntfy 主题里（约 12 小时），直接读回来判断是否重复，不需要数据库
const hdr = env => env.NTFY_TOKEN ? {Authorization: "Bearer " + env.NTFY_TOKEN} : {};
async function push(env, title, message, priority, tags) { let st = "未发送";
  for (let k = 0; k < 3; k++) { try { const r = await get("https://ntfy.sh/", 15000, {method: "POST", headers: hdr(env), body: JSON.stringify({topic: env.NTFY_TOPIC, title, message, priority, tags, click: PAGE})}); st = r.status; if (r.ok) return st; } catch (e) { st = e.message; }
    await new Promise(r => setTimeout(r, 4000)); }
  console.error("推送失败", st); return st; }
let memo = [];   // 读取失败时的后备（同一运行实例内有效）
async function history(env, now) { try { const r = await get(`https://ntfy.sh/${encodeURIComponent(env.NTFY_TOPIC)}/json?poll=1&since=12h`, 15000, {headers: hdr(env)}); if (!r.ok) throw new Error(r.status);
  return (await r.text()).trim().split("\n").filter(Boolean).map(JSON.parse).filter(m => m.event === "message").map(m => ({t: m.time * 1000, tags: m.tags || []})); } catch (e) { return memo.filter(m => m.t <= now && now - m.t < 12 * 3600000); } }
export async function job(env, now = Date.now()) {
  const c = await check(now), min = Math.min(3, Math.max(1, +env.MIN_LEVEL || 1)), sa = new Date(now + 7200000), slot = sa.getUTCMinutes() < 10;
  if (!(c.lvl || c.o60 >= 1 || slot)) return {...c, sent: null};                    // 平静时每小时只读一次历史，节省额度
  const h = await history(env, now), lastOf = p => h.filter(m => m.tags.some(p)).sort((a, b) => b.t - a.t)[0], L = lastOf(t => /^lvl\d$/.test(t));
  const pl = L ? +L.tags.find(t => /^lvl\d$/.test(t))[3] : 0, mins = L ? (now - L.t) / 60000 : 1e9;
  const send = async (ti, m, p, tags) => { memo.push({t: now, tags}); memo = memo.slice(-20); return {...c, sent: ti, status: await push(env, ti, m, p, tags)}; };
  // 升级立即发；橙、红持续时每 60 分钟提醒一次，黄色每 3 小时一次
  if (c.lvl >= min && (c.lvl > pl || mins >= (c.lvl >= 2 ? 60 : 180)))
    return send(`${NAMES[c.lvl]}${c.lvl <= pl ? "（持续）" : ""}`, `${ADVICE[c.lvl]}\n${c.why.join("；")}。\n卫星 ${c.satellite ?? "—"}（${c.ageMin ?? "—"} 分钟前）`, [0, 4, 5, 5][c.lvl], ["warning", "lvl" + c.lvl]);
  if (c.ok && c.lvl === 0 && pl >= min && mins >= 30) return send("预警解除", `上游降雨已减弱：近 30 分钟约 ${c.o30} mm。溪流水位可能仍在回落，请勿靠近。`, 3, ["white_check_mark", "lvl0"]);
  if (slot && !c.ok && !lastOf(t => t === "nodata")) return send("监测数据暂缺", "云端暂时取不到最新卫星降水，期间无法按雨量报警，请自行留意天气。恢复后自动继续。", 3, ["nodata"]);
  if (slot && c.ok && sa.getUTCHours() === 7 && !lastOf(t => t === "daily")) return send("云端监测正常", `每日 07:00 状态：卫星 ${c.satellite}，近 1 小时上游雨量 ${c.o60} mm。若某天未收到此消息，请检查云端报警。`, 2, ["daily"]);
  return {...c, sent: null}; }

export default {
  async scheduled(ev, env, ctx) { if (!env.NTFY_TOPIC) throw new Error("未设置 NTFY_TOPIC"); console.log(JSON.stringify(await job(env))); },
  async fetch(req, env) { const u = new URL(req.url), out = (o, s = 200) => new Response(JSON.stringify(o, null, 2), {status: s, headers: {"content-type": "application/json;charset=utf-8"}});
    if (u.pathname === "/test") { if (!env.NTFY_TOPIC || u.searchParams.get("key") !== env.NTFY_TOPIC) return out({error: "key 与 NTFY_TOPIC 不一致，或尚未设置 NTFY_TOPIC"}, 403);
      const c = await check(), st = await push(env, "测试推送", `云端报警已连通。当前：${NAMES[c.lvl]}，近 1 小时上游雨量 ${c.o60} mm。`, 4, ["test"]); return out({推送结果: st === 200 ? "成功" : `失败（${st}）${st === 429 ? "：ntfy 公共额度用尽，请设置 NTFY_TOKEN" : ""}`, 当前状态: c}); }
    if (u.pathname !== "/") return out({error: "not found"}, 404);
    return out({说明: "溪流洪水预警云端报警", 主题已设置: !!env.NTFY_TOPIC, ...(await check())}); }
};
