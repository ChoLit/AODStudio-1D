"""复制为 camera_custom.py，替换 frames() 内容后在校准窗口选择“自定义”。
在采集线程内打开设备，使用 try/finally 关闭。返回每帧的宽、高及一维行优先
无符号整数序列，像素值范围 0..(2**bits - 1)，须按有效位右对齐。
可用 settings['ms']、['frames']、['interval']、['bits']。
驱动请设置有限超时；通过异常向界面报告错误，不要在此线程操作 Tk 或 AWG。
"""
def frames(settings):
    raise NotImplementedError('请实现相机 SDK 采集接口')
    # for i in range(settings['frames']):
    #     yield width, height, pixels

