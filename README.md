# 小河沟短时洪水预警（Willow Park Manor）

比勒陀利亚东部 Willow Park Manor 内、Ouklipmuur Ave 旁一条季节性小溪的个人用短时洪水预警网页。小溪位置来自 OpenStreetMap；网页上可点选其他水系或自己沿河沟画线。

**在线使用：** https://xieyuchen18-eng.github.io/moreleta-flood-alert/

## 两种用法

| | 网页版（打开就用） | 本机实时雷达版（`monitor/`） |
|---|---|---|
| 数据 | EUMETSAT 卫星降水 + 闪电；嵌入 Lekwena 实时雷达画面 | NWU Lekwena 雷达数据 + 风暴追踪 + SAWS 官方预警 |
| 延迟 | 卫星约 20–30 分钟（雷达画面约 3 分钟，但只能看，不参与计算） | **约 3–5 分钟** |
| 自动预警 | 根据卫星数据 | 根据雷达数据，可推送到手机 |
| 需要 | 浏览器 | 电脑上装 Python，保持运行 |

Lekwena 雷达不允许网页跨站读取数据，所以要用雷达数据自动预警，只能在自己电脑上运行 `monitor/moreleta_monitor.py`。

### 本机实时雷达版

```bash
pip install pillow numpy
cd monitor
python moreleta_monitor.py --ntfy 你的私密主题名
```

Windows 也可以双击 `monitor/start_monitor_windows.bat`。每 3 分钟检查一次，记录写入 `moreleta_log.csv`。你家距雷达约 150 km，强对流看得清，弱降水可能偏小。

## 网页版功能

- **卫星降水**：EUMETSAT MTG 卫星 H SAF H40B 降水率，每 10 分钟一帧，读取过去 2 小时
- **闪电**：MTG 闪电成像仪（LI），近 30 分钟闪电以 ⚡ 标在地图上
- **上游集水区统计**：过去 30 分钟 / 1 小时面雨量、最大雨强
- **临近外推**：根据降水系统移动方向和速度，外推未来 60 分钟
- **扇形警戒区**：从住所朝约翰内斯堡方向展开，默认 100 km，分近圈 / 中圈 / 外圈（到约堡）/ 远圈
- **河道**：Moreleta Spruit（OpenStreetMap）
- **预警**：绿 / 黄 / 橙 / 红四级，可开启浏览器通知、警报声和 [ntfy](https://ntfy.sh) 手机推送

## 预警规则（默认，可在页面"设置"中修改）

| 等级 | 条件 |
|---|---|
| 黄色 | 上游集水区 1 小时面雨量（实况 + 外推）≥ 20 mm，或大片强降水 30 分钟内覆盖上游且雨量接近标准 |
| 橙色 | 上游 1 小时面雨量 ≥ 30 mm |
| 红色 | 上游 1 小时面雨量 ≥ 45 mm |

- 前 24 小时降雨 ≥ 25 mm 时，阈值下调 15%
- 扇区内的雷暴和远处降水只作"关注"提示，不单独升级
- 升级需连续两次刷新确认才通知（红色立即通知）；默认橙色及以上才通知

## 使用

直接打开上面的网址即可，页面每 10 分钟自动刷新。可拖动地图上的住所标记修正位置，设置保存在本机浏览器中。

也可以下载 `index.html` 用 Chrome / Edge 打开（需要联网）。

## 数据来源

- 降水与闪电：© EUMETSAT / H SAF，经 [EUMETView](https://view.eumetsat.int) WMS
- 数值预报降水：[Open-Meteo](https://open-meteo.com)
- 底图：© Esri
- 实时雷达：© North-West University [Lekwena Radar](http://www.lekwenaradar.co.za)（非商业个人使用）
- 官方预警：南非气象局 SAWS
- 河道：© OpenStreetMap contributors

## 免责声明

卫星降水是估算值，约有 20 分钟延迟，局地暴雨可能被低估。阈值为经验值，仅供个人参考，**不能替代南非气象局（SAWS）及市政官方预警**。河水上涨时请远离河岸和低洼过水路面，切勿涉水或驾车通过积水。

## 许可

MIT

## 云端报警（网页关闭时也能推送）

`cloud/alert-worker.js` 是一个 Cloudflare Worker：每 10 分钟检查上游卫星雨量、雷暴单体和（如有）雷达分析，达到等级时通过 [ntfy](https://ntfy.sh) 推送到手机。

1. 手机安装 ntfy，订阅一个不易猜到的主题名（相当于密码，请勿公开）。
2. 在 Cloudflare 控制台新建 Worker，将 `cloud/alert-worker.js` 全文粘贴并部署。
3. Settings → Variables and Secrets：添加 Secret `NTFY_TOPIC`。选填 `MIN_LEVEL`（1 黄 / 2 橙 / 3 红，默认 1）、`NTFY_TOKEN`。
4. Settings → Triggers → Cron Triggers：`*/10 * * * *`。
5. 打开 `Worker 网址/test?key=主题名`，手机应收到"测试推送"。

每天 07:00 会收到一条低优先级的"云端监测正常"；某天没有收到时，请检查 Worker。
