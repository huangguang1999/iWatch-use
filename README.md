# iWatch-use

**中文** · [English](README.en.md)

让 Claude Code、Codex 等 AI 助手直接操作你自己的 Apple Watch。

![iWatch-use 在真实 Apple Watch 上操作计算器和计时器](assets/demo.gif)

用一句话说出要做的事，助手就会在手表上打开 App、读取画面、点击、滑动、输入中文、转动表冠。命令经 Wi-Fi 直接发到手表，不用越狱，也不用 iPhone 上的「Apple Watch 镜像」。也可以操作 watchOS 模拟器，适合开发手表 App 时做自动化测试。

想操作 iPhone，请用 [iPhone-use](https://github.com/zhongerxin/iPhone-use)。本项目受它启发。

## 安装

把下面这段话发给本机的 Claude Code 或 Codex：

```text
请帮我安装和配置 iWatch-use：https://github.com/huangguang1999/iWatch-use

先读 README 和 scripts/install.py，再把仓库克隆到合适的目录，检查完整 Xcode 和 xcodegen，
运行 python3 scripts/install.py。

如果当前聊天还没有 wua_ 开头的工具，告诉我新开聊天后继续。
工具可用后按 iwatch-use 技能操作：用 wua_setup 列出手表，用我自己的开发团队配置我的手表，
启动后等 wua_ready 返回 ready=true，再截一张手表的图给我看。

开发者模式、配对、解锁手表和输入密码由我本人完成，需要时告诉我具体步骤，等我完成再继续。
没有我的同意，不要改动我的 Apple 开发者账号。
```

也可以自己动手：

```sh
brew install xcodegen
git clone https://github.com/huangguang1999/iWatch-use.git
cd iWatch-use
python3 scripts/install.py
```

安装脚本会登记到本机已有的 Claude Code 和 Codex。其他支持 MCP（AI 助手调用外部工具的通用协议）的软件，把 `python3 <仓库路径>/server/iwatch_use.py` 登记为 stdio 服务即可。

### 准备手表

需要 Mac、完整的 Xcode、Python 3.9 以上，以及一个能给真机签名的 Apple 开发团队。只用模拟器时不需要签名。

1. 让手表和 Mac 连同一个 Wi-Fi。
2. 在手表上打开「设置 › 隐私与安全性 › 开发者模式」，按提示重启。
3. 在 Mac 上打开 Xcode 的 Device Hub，点「+」，选 Pair Nearby Device，按手表上的提示配对。这种配对方式需要 watchOS 27。
4. 使用时戴着手表并解锁。

第一次启动要编译和安装，需要几分钟。手表可能弹出「输入密码」，这是系统在确认是否允许自动化操作，请在约 1 分钟内自己输入。错过了就重新启动一次。

## 能做什么

| 工具 | 用途 |
| --- | --- |
| `wua_setup` | 列出、选择手表，启动或停止手表上的执行程序 |
| `wua_ready` | 确认手表可以操作，并返回第一张截图 |
| `wua_observe` | 读取当前截图和屏幕上的控件 |
| `wua_apps` · `wua_open_app` | 查找和打开手表上的 App |
| `wua_tap` · `wua_long_press` · `wua_swipe` | 点击、长按、滑动，可以按控件名字或坐标 |
| `wua_type_text` | 输入文字，支持中文 |
| `wua_crown` · `wua_press_button` · `wua_back` | 转表冠，按表冠或操作按钮，返回上一页 |
| `wua_double_tap_gesture` | 触发「互点两下」手势 |
| `wua_scroll_find` · `wua_wait` | 滚动查找控件，等待控件出现 |
| `wua_batch` | 把最多 20 步合成一条命令，减少等待 |

每次操作后都会返回最新画面，助手看过结果再决定下一步。有多个同名控件时，它会列出候选，不会随便点一个。

## 工作原理

```text
Claude Code / Codex ──MCP──▶ Mac 上的 Python 服务 ──Wi-Fi──▶ 手表上的执行程序（XCUITest）
```

执行程序用的是苹果自带的界面测试框架 XCUITest，所以能读到控件的名字和位置，而不只是截图。watchOS 真机不允许 App 监听网络端口（[TN3135](https://developer.apple.com/documentation/technotes/tn3135-low-level-networking-on-watchos)），所以命令和结果以小文件的形式，由 Xcode 自带的 `devicectl` 传送。

没有第三方服务器，也不收集使用数据。截图和配置保存在 `~/.local/share/iwatch-use/`。你用的 AI 助手会看到手表截图，请按它的隐私政策判断哪些画面适合让它看。

## 限制

- **比手指慢。** 在真机上，一次点击约 2 到 4 秒，转表冠约 8 秒，输入一段文字约 12 秒。已知的连续步骤用 `wua_batch` 合并会更快。Wi-Fi 不好或手腕放下时会慢很多。
- **手表要解锁。** 摘下手表后会自动锁定，这时只能看，不能打开 App。
- **表盘上读不到控件**，只能看截图点坐标。
- **有些 App 需要用 `wua_open_app` 打开**，从 App 列表点开的读不到控件。
- **支付、打电话、发消息、紧急呼叫这类操作**，技能里写明了要先问你。密码只能由你自己输入。

目前只在 Apple Watch Ultra 2（watchOS 27.2.1、Xcode 27.2）上做过真机验收，34 项检查全部通过，记录见 [VALIDATION.md](VALIDATION.md)。操作按钮还没有试过。执行程序的最低版本是 watchOS 10，其他型号和系统版本还没有测过，欢迎反馈。

仓库里还有一个[镜像模式](docs/mirroring.md)，通过配对的 iPhone 操作手表，手表上不装东西。它是早期原型，没有在真实手表上验收过，默认不安装。

## 常见问题

**在 Device Hub 里看不到手表。** 先确认手表和 Mac 在同一个 Wi-Fi，再在手表上重新打开「开发者模式」页面。

**提示 `signing_failed`。** 默认只用这台 Mac 上已有的证书和描述文件。需要时可以在 `wua_setup` 里加 `allow_provisioning: true`，让 Xcode 在你的开发者账号里登记手表和 App ID。

**不想戴着手表用。** 可以在手表「设置 › 密码」里关闭「手腕检测」。代价是心率、睡眠、摔倒检测等功能会停用，手表也不再自动锁定，用完请重新打开。

**怎么卸载。** 先停止执行程序（`wua_setup` 的 `stop`），再在手表上删除 iWatch-use 和 IWatchUseRunner-Runner 两个 App，最后运行 `claude mcp remove -s user iwatch_use` 或 `codex mcp remove iwatch_use`。

## 参与开发

```sh
git submodule update --init   # 镜像模式的测试需要
python3 -m unittest discover -s tests
python3 scripts/check.py
python3 scripts/e2e_direct.py  # 在已配置的手表或模拟器上跑完整检查
```

改代码前请先读 [AGENTS.md](AGENTS.md)。

## 许可

MIT。使用或参考的开源项目见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。本项目与 Apple 无关，Apple Watch 是 Apple Inc. 的商标。
