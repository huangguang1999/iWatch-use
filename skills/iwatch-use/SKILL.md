---
name: iwatch-use
description: 通过配对 iPhone 的 Apple Watch 镜像读取和操作真实手表。初始化现有 iPhone-use，校准显示区域，再截图、点击、滑动及按镜像表冠/侧边按钮。适用于 Series 6 及以后机型，不支持 SE；当前版本需要真机联调。
---

# 使用 iWatch-use

先核对用户希望操作的手表型号与配对 iPhone。默认当前 iPhone-use 配置不一定属于目标手表，不根据连接设备列表中的其他人手表推断归属。Apple Watch 镜像支持 Series 6 及以后机型，SE 不支持；具体以 Apple 官方文档及目标手机实际入口为准。

## 初始化

1. 调用 `wua_doctor` 确认上游与设备配置。缺依赖只初始化 `vendor/iphone-use` 子模块；上游默认复用已有手机状态和 WDA。配置缺失、服务未启动或签名问题用 iPhone-use 的安装技能处理，不重新实现安装、不对手表安装 Runner。
2. 调用 `wua_ready`。只有 `ready=true` 表示当前校准镜像通过检查；`phone_ready=true` 或 Settings 已打开均不足以操作手表。`recover=false` 仅用于明确的只读诊断或不重启要求。
3. `calibration_required` 时查看完整手机截图。`wua_open_mirroring` 尝试按当前可见控件进入“设置 → 辅助功能 / 无障碍 → Apple Watch 镜像”。入口不可见或不唯一时只返回截图，不盲滑；用 iPhone-use 按实际画面补齐导航，或请用户在配对手机打开镜像。
4. 确认手机显示的手表画面正在实时变化。根据手机截图的 `pixel_to_point` 得到 iPhone 点坐标，只选择**内部显示区域**，不包含外壳、表冠和侧边按钮。调用 `wua_calibrate(screen=..., screen_confirmed=true)`。默认识别常见中英文镜像按钮标签；未匹配时只从实际树复制 `crown_label`、`side_button_label`。两个按钮必须各自唯一、可见、不重叠，并在显示区域外。标签缺失就是当前实现的阻塞条件，不能杜撰控件或改成点任意手机坐标。

`screen_confirmed=true` 是调用者基于实际截图作出的确认，不是默认值。截图里只有手表外壳、加载中、断线或锁定时不要确认。按钮可见不构成独立的手表网络连接验证；冻结画面须从真实交互及后续截图判断。

## 操作与观察

- 默认 `wua_observe(mode="both")` 返回手表局部截图与 iPhone 树中落在手表内的节点。节点不是完整 watchOS App 树，缺失时从截图定位。
- 图像像素 `(px, py)` 换算为手表局部点：`x=px*image.pixel_to_point[0]+image.point_offset[0]`；y 同理。`wua_tap` 的坐标不再加手机上的镜像偏移。
- 点击、滑动和按钮都带本 MCP 进程最新返回的 `observation_id`，最多保留 120 秒。默认动作返回下一次观察；复用其新 ID，不为了“验证一次点击”另开无意义的读取。`observe="none"` 后必须先重新观察再发动作。
- `wua_press_button(name="crown")` 点击镜像表冠；`side` 点击镜像侧边按钮；Ultra 的 `action` 必须校准真实按钮后使用。绝不将表冠映射到 iPhone Home。表冠旋转与长按尚未实现。
- `wua_swipe.direction` 是手指移动方向，每次只滑一次，不因收到 accepted 就声称内容移动。未知列表每次根据新画面决定下一步。
- `verified=false` 是普通动作未作业务验收，不代表失败。动作超时或 `uncertain=true` 不重放；先观察实际结果。最终任务完成以关键画面、文字或真实结果为依据。

## 状态变化与认证

设备、前台 App、视口或镜像按钮位置改变，镜像关闭、断线/锁定文字或原生 Alert 出现时动作被拒绝。读取当前画面，解决原因，重新校准。设备检查、镜像检查和动作持有与 iPhone-use 相同的操作锁；`device_busy` 时等现有操作结束，不能按端口杀进程。

遇密码、验证码、Face ID 或手机/手表解锁，交给用户完成，不索取凭据。按 iPhone-use 的认证技能暂停预览和设备调用；通过宿主问题工具说明平台、目标设备、需要操作的页面及完成后的步骤，实际收到用户完成回复后才继续。通道恢复不重放业务动作。

## 验证边界

当前版本是本地真机联调原型。fixture 测试、手机 READY、两个镜像按钮可见和本地编译通过，都不能代替真实 Apple Watch 的动作验收。依赖锁定 iPhone-use 0.3.6；版本更新需重验 Runtime 校验、会话和锁的契约。

第一版未实现手表 App 的 bundle 启动、文字输入、表冠旋转、长按、watchOS 模拟器及独立直连手表。需要这些功能时说明当前缺项，不改用手机能力冒充手表能力。
