# 镜像模式（实验性）

不在手表上安装任何东西，而是通过配对 iPhone 的「Apple Watch 镜像」点击和滑动手表。它建立在 [iPhone-use](https://github.com/zhongerxin/iPhone-use) 之上，需要先让 iPhone-use 能操作这台手机。

**它还没有在真实 Apple Watch 上验收过，默认不安装。** 一般情况请用 [README](../README.md) 里的直连方式。下面的说明写给想继续开发或试用镜像模式的人。

不支持：转表冠、长按、输入文字、按 bundle ID 打开 App、模拟器。

Apple 官方说明：[通过 iPhone 控制 Apple Watch](https://support.apple.com/zh-cn/guide/watch/apd890848603/watchos)、[在 iPhone 上与 Apple Watch 交互](https://support.apple.com/zh-cn/guide/iphone/iph9827f4f4a/ios)。Apple Watch Series 6 及以后机型支持镜像；Apple Watch SE 不支持。实际可用性还取决于配对手机、系统版本和连接状态。

## 安装

```sh
git submodule update --init
claude mcp add iwatch_mirroring -- python3 "$PWD/server/iwatch_mirroring.py"   # Codex：codex mcp add iwatch_mirroring -- …
```

工具名和直连方式有重叠，同一个任务只用其中一个服务。

默认使用 iPhone-use 当前配置的手机。`IPHONE_USE_STATE_DIR` 可以指定 iPhone-use 的状态目录，`WDA_URL` 可以指定已有的本机服务，`IWATCH_USE_STATE_DIR` 可以改变校准数据的保存位置。校准绑定手机、前台 App、画面尺寸和两个镜像按钮的位置；切换设备、旋转手机、镜像关闭或布局变化时会停止动作，要求重新校准。

## 工具

| 工具 | 用途 |
| --- | --- |
| `wua_doctor` | 依赖、现有手机配置、校准状态诊断；不启动或安装 WDA |
| `wua_ready` | 验证手机通道和已校准镜像；`ready=false` 时按具体缺项继续 |
| `wua_open_mirroring` | 沿实际控件打开镜像入口；入口不可见时返回截图和下一步，不盲滑 |
| `wua_observe` | 未校准时返回完整手机；校准后返回手表截图和区域内控件 |
| `wua_calibrate` | 从当前手机截图指定手表显示区域，确认表冠和侧边按钮 |
| `wua_tap` | 在手表局部点坐标点击一次 |
| `wua_swipe` | 在手表显示区域内滑动一次 |
| `wua_press_button` | 点击镜像的表冠、侧边按钮或已校准 Action 按钮 |

`wua_calibrate.screen` 使用 **iPhone 点坐标**，不是截图像素，也不是包含外壳的整个手表框。`screen_confirmed=true` 表示调用者已查看当前截图并确认这是实时手表显示区域。必须能从当前树找到两个不同的镜像按钮；缺失或标签不明确时停止校准，不能凭手机上有“Apple Watch”字样认定镜像已连接。

动作必须带同一 MCP 进程最新返回的 `observation_id`，有效期为 120 秒。默认动作后返回下一帧截图；先据此判断结果再继续。截图像素换算为手表局部点坐标：

```text
x = pixel_x * image.pixel_to_point[0] + image.point_offset[0]
y = pixel_y * image.pixel_to_point[1] + image.point_offset[1]
```

每个动作的设备检查、镜像检查和实际执行共用上游同一把操作锁，防止与其他 iPhone-use 进程交错。仍需避免人在操作期间手动切页；软件无法把人工触摸和自动化原子化。动作异常或超时不自动重放，`action_executed` 只表示发送了动作，最终业务结果需要看实际画面。

镜像只转发画面，手表 App 的内部控件树可能不完整；本项目返回的节点来自 iPhone 的辅助功能树。按钮可见和调用者确认不是独立的手表网络探活，连接错误文本可见时会停止动作；画面冻结等情况仍需通过连续观察判断。镜像按钮缺乏可识别标签的系统版本不在当前实现的验证范围内。

## 使用步骤

先核对用户希望操作的手表型号与配对 iPhone。默认当前 iPhone-use 配置不一定属于目标手表，不根据连接设备列表中的其他人手表推断归属。Apple Watch 镜像支持 Series 6 及以后机型，SE 不支持；具体以 Apple 官方文档及目标手机实际入口为准。

## 初始化

1. 调用 `wua_doctor` 确认上游与设备配置。缺依赖只初始化 `vendor/iphone-use` 子模块；上游默认复用已有手机状态和 WDA。配置缺失、服务未启动或签名问题用 iPhone-use 的安装技能处理。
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

## 真机验收步骤

1. 核对目标手表型号及配对手机，确认目标手机的 iPhone-use READY。
2. 开启镜像，读取完整手机截图，确认手表画面实时更新。
3. 用实际显示区域、两个镜像按钮校准；`wua_ready` 返回 `ready=true`。
4. 按表冠进入 App 列表，再按表冠返回，核对两次真实画面。
5. 打开手表“设置”，向上滑一次，核对实际内容移动；返回表盘。
6. 关闭镜像，再发送一个手表动作，确认被拒绝且手机没有收到点击。
7. 换页、旋转、锁屏和断线分别确认停止或要求重新校准。

完成这些步骤前，产品状态保持“真机联调原型”。
