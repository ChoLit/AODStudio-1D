# AODStudio-1D

**[中文使用说明 · 快速开始与界面图解](docs/USAGE.md)**

Windows 一维光镊工作台，提供静态阵列、光强均匀化、重排列、定向搬运、波形分析和测量队列。

## 源码启动

1. 安装 Windows x64 Python 3.13（含 Tk）、Visual Studio 2022 C++ 桌面开发工具及 Windows SDK。
2. 从 Spectrum 官方 SDK 将 c_header 和 common 放到 studio 下，保留 spcm_lib_card.cpp、头文件和 ostools 子目录结构。实机另装板卡和相机驱动。
3. 在 studio 目录依次运行 `.\build.cmd`、`python static_test.py` 和 `python panel.py --release-check`。通过后运行 `.\run.cmd`。完整操作见 [工作台手册](studio/操作说明.html)。
4. 初始为空方案。先用示例做离线检查，再配置自己的设备。请勿直接以示例驱动功放。算法 DLL 需本地编译，独立自动化 wheel 未随源码发布。

按实际装载数居中时，在重排列中将数量、起点设为 0，选择恢复连续。脚本示例见 [centerAll.json](centerAll.json)。

[三程序联动指南](INTEGRATION.md)

© Hao Lab @ GSCAEP。第三方组件权利归原作者所有。
