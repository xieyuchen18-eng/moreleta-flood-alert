# 溪流洪水预警 · 数据存档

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
