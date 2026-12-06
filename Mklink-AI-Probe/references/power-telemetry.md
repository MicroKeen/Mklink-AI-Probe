# VCC 输出测量

读数来自下载器 VCC 输出端的 ADC。桌面、Web、CLI、SDK 和 MCP 使用同一套测量单位和有效性规则。上位机根据本次握手选择固件支持的查询方式。

| 下载器 | 电压 | 电流 | 功率 |
|---|---|---|---|
| V3 | 实测 | 不支持 | 不支持 |
| V4 | 实测 | 实测 | 实测电压 × 实测电流 |

## 调用

- MCP 可用 `get_power(probe=...)` 指定下载器。已连接时可用 `get_power()` 读取当前下载器。
- CLI：`python -m mklink power-read --port COM4 --json`，端口替换为实际命令口。
- Python：已连接的 `Device` 调用 `device.get_power()`。
- 下载器通过原生 INFO 声明 `NATIVE_POWER_V1=1` 时，读取使用 MUX GET。其余支持测量的 V3/V4 固件沿用 `cmd.get_power()`。

当前 V2 固件未提供功耗查询、可编程供电、蜂鸣和自动扫描/跟随 Vref 接口。收到型号不支持提示时停止，不把缺少读数当成零，也不要承诺升级即可获得支持。

这是只读查询，无需供电电压确认；它不调用开关供电、复位、目标内存读取或设置电压。
不得为了取得读数自动调用 `set_power_on`。调整供电仍遵循原有逐次电压确认规则。
需要仅连接下载器、不初始化目标调试口时使用 CLI `power-read`。

## 返回值

```json
{"voltage_mv":3300,"current_ma":12.345,"power_mw":40.739,"current_supported":true,"sample_age_ms":10}
```

上述是示例值。V3 的 `current_supported=false`，`current_ma` 和 `power_mw` 为 `null`。
采样尚未完成滤波预热或 ADC 读取失败时，相应测量为 `null`；不能解释成零。
实测 `0` 是有效值。旧固件、响应损坏或超过 1000 ms 的陈旧快照会报错，不伪造读数。

测量来自后台周期采样、10 点均值滤波；V4 功率是滤波电压与电流的乘积，
不是高频瞬时功率、累计能量或精密功率分析仪测量。电压直接使用 ADC 换算值，
不套用屏幕显示的固定偏移。`sample_age_ms` 是发布快照至查询时的时差。

同一命令口不能同时用于 RTT/SystemView/VOFA/SuperWatch 流和该查询。
先停止采集并按正常流程恢复空闲命令会话，不发送原始命令绕过占用检查。
