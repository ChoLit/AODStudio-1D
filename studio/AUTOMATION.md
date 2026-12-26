# AOD Studio 独立自动化包 API 参考

以下接口仅适用于另行构建的自动化包。此源码版不附 wheel。工作台与 PyBSI 联动请看 [联动指南](../INTEGRATION.md)。独立脚本接管板卡前请先停止 GUI 输出、断开板卡并停止采集。

## 编辑、生成、保存

```python
import aodstudio as aod

cfg = aod.example_config("25x1")   # 或 aod.load_config("project.json")
before = aod.generate(cfg)
ch = cfg["channels"][0]
ch["gain"] = 0.9 * float(ch["gain"])
after = aod.generate(cfg)
print(before.matches(after), before.crc32, after.crc32)
print(after.frames, after.order, after.sample_rate)
print(after.metadata["axes"][0]["tones"][0])
print(after.samples[:8].tolist())
```

- `cfg` 为普通字典。每行 `points` 依次为频率 MHz、基础 DAC 振幅、初相 rad，`gain` 为百分数。改变点数时同步修改 `count`。生成时检查闭合频率、量程与交织。生成后修改字典不改变已生成波形。返回的 `wave.config` 和 `wave.metadata` 都是副本。
- `samples` 为只读交织 int16 视图，`order` 给出物理通道顺序，`frames` 为每路点数。可选 NumPy 读取方式为 `np.frombuffer(after.samples, dtype="<i2").reshape(after.frames, len(after.order))`。未启用的填充通道也占交织位置。
- `aod.generate(cfg, source="quick")` 使用总配置中的快速测试页或旧版快速测试 JSON。`wave.export(path)` 对静态阵列创建新目录并写出数组和频点表，对快速波形写入新的原始交织文件。
- `aod.save_config("edited.json", after.config)` 保存编辑结果。程序不会自动替换原始配置。传入已有文件名时将覆盖对应文件。
- `matches` 比较采样率、循环长度、物理交织顺序、使能、量程及样本 CRC32。结果不能验证模拟电压、相位或瞬时播放位置。

## 离线均匀化

```python
cfg = aod.example_config("survey_reference")
result = aod.uniformize(cfg, rounds=3)
print(result.best_round, result.rms_fraction, result.history)
best = aod.generate(result.best_config)
```

`rms_fraction` 为相对 RMS，乘 100 得到百分数。默认不保存测量文件。指定 `results="results"` 将在其中保存独立记录和 ZIP。迭代采用总配置中的算法、光强模式、修正表和 ROI。离线模拟不能预测实机光强。

## 实机控制

先在“程序设置”确认厂商 SDK。Python 复用本机已记录的驱动地址，不弹窗。Spectrum 需要 64 位驱动，PCO 需要 SC2 SDK，Basler 需要 pylon 和 pypylon。

```python
import aodstudio as aod
boards = aod.list_boards()           # {编号: (型号代码, 序列号)}
cameras, warnings = aod.list_cameras()
print(boards, cameras, warnings)
```

下列函数须由实验人员明确调用。请核实 `serial`、实际启用通道、频段、负载及功放安全范围。预初始化会配置板卡；播放会输出射频。只对当前未播放、已关闭输出的板卡调用。

```python
def test_output(index, serial, wave):
    with aod.AWG(index, serial=serial) as card:
        card.prepare(wave)           # 可选，输出关闭
        card.play_for(wave, 1.0)     # 秒，硬件限次，向下取完整周期
        print(card.status())

def acquire_once(index, serial, wave, camera):
    with aod.AWG(index, serial=serial) as card:
        card.play(wave)              # 循环播放，显式 stop 或退出 with 时停止
        assert card.playing.matches(wave)
        frame = aod.capture(camera, exposure_ms=0.15, bits=14, frames=3)
        card.stop()
        return frame
```

`camera` 从扫描结果中按型号和序列号明确选取。返回值是宽、高、像素累计数组、原始峰值、帧数。累计值除以帧数得到每像素平均 ADU。这里没有硬件同步或额外等待，实际实验请按触发、稳定和相机读出时间安排采集。

`card.status()` 返回连接、序列号、状态寄存器、已确认播放的 Waveform、操作耗时和关断异常。连续播放时不允许直接覆盖，切换须先停播。接口为单线程同步使用，短时测试优先使用 `play_for`，时长至少覆盖 100 ms 完整周期。不要依赖进程被强制终止后的软件关断。

## 实机均匀化

```python
def optimize(index, serial, camera, cfg):
    with aod.AWG(index, serial=serial) as card:
        result = aod.uniformize(cfg, awg=card, camera=camera, results="results")
        assert card.playing.matches(aod.generate(result.best_config))
        return result
```

同时传入已连接的空闲 AWG 和已选相机会立即启动实机闭环，无 GUI 二次确认。过程中会中断输出，可能丢失已装载原子。完成后在 with 内保持最佳波形，退出时关断。需要停止时可为 `uniformize`、`play_for` 或 `capture` 传入 `cancel=threading.Event()`，由其他线程设置事件，仍需等待当前驱动调用返回。此版本提供标准循环播放和光强反馈，未实现相机硬件触发同步、无缝序列切换或原子重排列。

