# Third-party notices

This project uses iPhone-use by ZHONG XIN, licensed under MIT:
https://github.com/zhongerxin/iPhone-use

Pinned source: `66385cc35076d18ac8bbbbf3b6794362d0c74ca9` (0.3.6).
Its copyright and full license are preserved in `vendor/iphone-use/LICENSE`.
The shared-session transaction in `server/backend.py` adapts the locking and
session-cache behavior from upstream `server/iphone_use.py::Runtime.call`.
That behavior retains the following notice:

Copyright (c) 2026 ZHONG XIN

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

WebDriverAgent and appium-ios-device are managed by iPhone-use. Their notices
and installation requirements are in its THIRD_PARTY_NOTICES.md and README.

## agent-device

The idle-wait skip in `runner/Runner/Commands.swift` (`fast`) follows the approach of
callstack/agent-device (https://github.com/callstack/agent-device), MIT License,
Copyright (c) 2026 Callstack. The MIT permission notice above applies equally.
