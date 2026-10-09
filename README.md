# iWatch-use

让 AI 通过配对 iPhone 的 **Apple Watch 镜像**读取和操作真实 Apple Watch。

基于 [iPhone-use](https://github.com/zhongerxin/iPhone-use) 的 Python 执行服务，复用现有 WebDriverAgent、设备配置、会话和操作锁。无需在手表上安装 Runner。当前是供真机联调的 **0.1.0 原型**，尚未完成真实 Apple Watch 验收。

```text
Codex / MCP client → iWatch-use → iPhone-use / WDA
                                      ↓
                            配对 iPhone 的手表镜像
                                      ↓
                                 Apple Watch
```

## 适用范围

Apple 官方说明：[通过 iPhone 控制 Apple Watch](https://support.apple.com/zh-cn/guide/watch/apd890848603/watchos)、[在 iPhone 上与 Apple Watch 交互](https://support.apple.com/zh-cn/guide/iphone/iph9827f4f4a/ios)。Apple Watch Series 6 及以后机型支持镜像；Apple Watch SE 不支持。实际可用性还取决于配对手机、系统版本和连接状态。

第一版提供镜像入口引导、校准、手表区域截图、区域内控件、点击、四向滑动，以及镜像上的表冠、侧边按钮和可选 Action 按钮。表冠旋转、长按、文字输入、通过 bundle ID 启动手表 App、模拟器和独立直连手表暂未实现。

## 准备与安装

1. macOS、Python 3.9+、完整 Xcode，以及已在**手表配对手机**上工作的 iPhone-use / WDA。
2. 手表在手机附近并解锁；在配对手机的“设置 → 辅助功能 / 无障碍 → Apple Watch 镜像”打开镜像，确认手机上显示的是可交互的实时手表画面。
3. 初始化锁定版本的依赖：

   ```sh
   git submodule update --init --recursive
   python3 scripts/check.py
   ```

   生成的 source ZIP 已包含依赖，解压后可跳过 `git submodule`，直接运行检查与安装。

4. 安装本地 Codex 插件、技能和 MCP（明确执行此命令才修改 Codex 注册）：

   ```sh
   python3 scripts/install.py
   ```

   脚本从当前源码生成安装包，注册 `iwatch-use-local` 本地 marketplace，安装插件和技能，再注册同一命名空间的 MCP。重连或新开 Codex 聊天后，加载 `iwatch_use` 的 `wua_` 工具。其他 MCP 客户端可使用 [.mcp.json](.mcp.json)，将 `${PLUGIN_ROOT}` 换为实际项目绝对路径。使用指引见 [skills/iwatch-use/SKILL.md](skills/iwatch-use/SKILL.md)。

默认复用 iPhone-use 当前配置的手机。多个手机时，先核对 `wua_doctor` 的设备指纹，并使用 iPhone-use 配置正确的配对手机；不要对任意已连接手机操作。可用 `IPHONE_USE_STATE_DIR` 指定 iPhone-use 的状态目录，`WDA_URL` 指定已有 loopback 服务。

运行状态默认保存在 `~/.local/share/iwatch-use/`，可用 `IWATCH_USE_STATE_DIR` 改为仓库外的目录。校准绑定手机指纹、前台 App、视口和两个镜像按钮的标签、位置。切换设备、旋转手机、镜像关闭、出现原生警告或布局变化时停止动作，重新观察和校准。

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

## 开发验证

```sh
python3 -m unittest discover -s tests -v
python3 scripts/check.py
python3 scripts/package.py
python3 server/iwatch_use.py --call wua_doctor
python3 server/iwatch_use.py --call wua_ready --arguments '{"recover":false}'
```

`--call` 用于一次性诊断；动作依赖同一进程中的观察记录，使用持续连接的 MCP 客户端执行。测试使用明确标注的镜像 fixture，覆盖坐标缩放、设备与布局变化、镜像退出、并发锁、错误及不确定动作。真机步骤与结果记录在 [VALIDATION.md](VALIDATION.md)，不能把 fixture 或手机 READY 当作 Apple Watch 验收。

## 来源与许可

MIT。上游 iPhone-use 0.3.6 固定在提交 `66385cc35076d18ac8bbbbf3b6794362d0c74ca9`。适配器使用其 `Runtime` 和执行校验；依赖更新必须重新检查这部分契约。上游源码和 MIT 声明保留在子模块中，致谢见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
