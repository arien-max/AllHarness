# AllHarness Windows packaging

方案 A 的 Windows 10/11 原生封装链：

- 官方已签名 Python **3.11.9 Embeddable (amd64)**，SHA-256 锁定为
  `009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b`
- 纯 Win32 C 启动器：
  - `allharness.exe`：Console 子系统，继承 stdin/stdout/stderr，Job Object 防孤儿，透传子进程退出码
  - `allharnessw.exe`：GUI 子系统，`CREATE_NO_WINDOW` 启动 `pythonw.exe -I -m agent_board.cli tray`
- 原生 WebView2 桌面客户端壳 `allharness-client.exe`：独立窗口嵌入本地 Cockpit，安装后的用户入口不再默认打开外部浏览器
- Inno Setup 6 安装包脚本 `allharness.iss`（Per-User 默认免 UAC，支持 `/ALLUSERS`）
- 纯 Python stdlib 的构建与验包脚本，不依赖 pip/Pillow/PyInstaller

## 目录

```text
launcher/launcher.c           # Win32 C 双模式启动器
launcher/app.manifest         # asInvoker / Win10+11 supportedOS / PerMonitorV2
launcher/version.rc.in        # VERSIONINFO + manifest + icon 资源模板
client/allharness_client.cpp  # WebView2 原生桌面客户端壳
build_windows.py              # 下载校验、stage、编译、zip、调用 ISCC
allharness.iss                # Inno Setup 6 安装包脚本
smoke_test_bundle.py          # 隔离环境冒烟、桌面客户端窗口与 Authenticode 验签
```

构建临时文件、stage 与产物默认都在仓库内：

```text
var/dist/allharness-windows/
  cache/                 # 官方 embeddable zip / WebView2 SDK nupkg 缓存（可离线复用）
  build/                 # rc/obj/res/app.ico/msvc-env.bat
  stage/                 # 最终便携目录原型
  AllHarness-<ver>-win64-portable.zip
  AllHarness-Setup-<ver>-x64.exe   # 安装 Inno Setup 6 后才有
  build-summary.json
```

## 本地构建

在仓库根目录运行：

```bash
python tools/agent_board/packaging/windows/build_windows.py --skip-installer
```

首次会下载官方 embeddable zip 并校验 SHA-256；之后命中 `cache/`，离线也可重复构建。
如果已经有官方 zip，可直接指定（哈希仍必须匹配锁定值）：

```bash
python tools/agent_board/packaging/windows/build_windows.py \
  --python-zip D:/cache/python-3.11.9-embed-amd64.zip \
  --skip-installer
```

完整构建（需要 Inno Setup 6 的 `ISCC.exe` 在 PATH 或标准安装目录）：

```bash
python tools/agent_board/packaging/windows/build_windows.py
```

不想写入系统安装时，Inno Setup 官方安装器支持 portable 模式。先核对下载文件 Authenticode
签名有效且发布者为 `Pyrsys B.V.`，再安装到输出目录并把该目录临时放入 PATH：

```powershell
.\innosetup-6.7.4.exe /PORTABLE=1 /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER `
  /DIR="$PWD\var\dist\allharness-windows\tools\inno-setup-6.7.4"
$env:PATH = "$PWD\var\dist\allharness-windows\tools\inno-setup-6.7.4;$env:PATH"
python tools/agent_board/packaging/windows/build_windows.py
```

改变输出目录：

```bash
python tools/agent_board/packaging/windows/build_windows.py \
  --out-dir var/dist/allharness-windows \
  --skip-installer
```

## 编译器探测

优先探测 MSVC：

1. 当前 PATH 中同时存在 `cl.exe`、`link.exe`、`rc.exe`；或
2. 通过 `vswhere.exe` 找到 Visual Studio Build Tools 并调用 `vcvars64.bat`。

否则回退到 MinGW-w64：`gcc.exe/g++.exe + windres.exe`。两条链都不需要手工改写源码；`launcher.c`
只使用 Win32 API 和 C 标准库，客户端壳使用 Win32/C++17 与 WebView2 稳定基础 API。MSVC 使用 `/MT`
静态 CRT，MinGW 使用 `-static`，因此启动器和客户端本身不依赖额外编译器运行时 DLL。

WebView2 SDK 固定为 `microsoft.web.webview2` **1.0.4314.35**，SHA-256：
`90778deb1b77e36292828b4b5833c9255c27533f40e0ddd55891ae718944edc4`。
构建脚本只提取 x64 `WebView2Loader.dll` 与许可证旁路文件到 stage；客户端运行时动态加载该 DLL。
机器仍需要 WebView2 Evergreen Runtime（Windows 11 和多数 Windows 10/Edge 环境已内置）。若 Runtime
缺失或初始化失败，客户端不会静默失败：本地服务就绪后会回退到 Edge/Chrome `--app=` 窗口或系统默认浏览器。

## 签名

内部启动器签名（示例按本机 signtool 参数调整；`{file}` 会被替换成待签名文件）：

```powershell
python tools/agent_board/packaging/windows/build_windows.py `
  --sign-inner-cmd "signtool sign /fd SHA256 /td SHA256 /tr <timestamp-url> /a {file}"
```

安装包签名：

```powershell
python tools/agent_board/packaging/windows/build_windows.py `
  --sign-installer-cmd "signtool sign /fd SHA256 /td SHA256 /tr <timestamp-url> /a {file}"
```

Python 官方 runtime 已带签名；脚本不会重签这些文件。便携 zip 与安装包的 `.sha256`
旁路文件会自动生成；如果签了安装包，checksum 在签名后重新计算。

## 冒烟验包

```bash
python tools/agent_board/packaging/windows/smoke_test_bundle.py \
  --stage var/dist/allharness-windows/stage
```

覆盖点：

- 剥离宿主机 Python 的 PATH/PYTHON* 环境后运行，证明 embeddable runtime 自洽
- PE 头校验：`allharness.exe` 为 x64 Console，`allharnessw.exe` 为 x64 Windows GUI
- VERSIONINFO：`ProductName=AllHarness`、版本号、各自 `OriginalFilename`
- `version` / `harnesses` 子命令
- 用带空格和中文的临时 workspace/state 参数启动 `serve --port 0`，验证 `/_board` HTTP 200
- 通过真实 Win32 console Ctrl+C 事件验证优雅退出；当前服务后台线程收尾通常约 10–13 秒
- 强杀外层 launcher，验证 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 不留下 embedded `python.exe` 孤儿
- 启动 `allharness-client.exe`，通过 UI Automation 验证原生 WebView2 窗口真实渲染 Cockpit 解锁页、存在 renderer 进程，且关闭后无 client/WebView2 残留
- PowerShell `Get-AuthenticodeSignature` 检查 runtime 下全部 `.exe/.dll/.pyd` 为 `Valid`

签名事实需要准确理解：3.11.9 embeddable zip 中 Python/PSF 发布的二进制均由
`Python Software Foundation` 签名；`vcruntime140.dll` 与 `vcruntime140_1.dll` 是微软 CRT
redistributable，只能由 Microsoft 签名。验包脚本要求全部签名 `Valid`，PSF 文件必须是 PSF 签名，
并对这两个必需的微软运行库做显式白名单统计；这不是降低校验，而是官方包的真实签名结构。

## 安装版凭据隔离

安装版 launcher 会在子进程环境中移除遗留宿主集成的旧版维护密钥环境变量（仅通过 `env_compat` 兼容层统一收敛）。
这样本机为其它源码部署遗留的弱测试 key 不会让安装版 tray 无法启动；未设置 canonical key 时仍使用
private state 下自动生成的高强度 `admin-token`。该清理只影响 launcher 子进程，不会修改用户或系统环境变量。
`ALLHARNESS_KEY` / `ALLHARNESS_VIEW_KEY` 仍是安装版的显式凭据入口。

## Inno Setup 行为

`allharness.iss` 的关键配置：

- `ArchitecturesInstallIn64BitMode=x64compatible`
- `PrivilegesRequired=lowest` + `PrivilegesRequiredOverridesAllowed=dialog commandline`
- 默认 Per-User 安装到 `{autopf}\AllHarness`（非管理员模式下即 `%LOCALAPPDATA%\Programs\AllHarness`）
- `/ALLUSERS` 可切到管理员模式；`/CURRENTUSER` 可强制回 Per-User
- `AppMutex=Local\AllHarnessGatewayTray` + `CloseApplications=yes`
- 安装任务：
  - 精准增删 `HKCU\Environment\Path` 中的 `{app}` 条目，不覆盖系统 PATH，并广播 `WM_SETTINGCHANGE`
  - 桌面快捷方式（指向 `allharness-client.exe`，即桌面客户端窗口）
  - 登录自启（`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 的 `AllHarness` 值，默认不勾选；指向 `allharnessw.exe --autostart`，只驻留托盘/本地服务，不自动弹客户端窗口）
- 完成页默认勾选「Launch AllHarness client now」，使用 `runasoriginaluser` 启动 `allharness-client.exe`
- Before install/uninstall, setup gracefully closes the client window and hidden tray window with `WM_CLOSE`, then waits for their processes to exit; this avoids force-killing the embedded Python runtime or leaving locked runtime DLLs behind.
- 关闭客户端窗口只关闭壳；已由托盘启动的本地服务会继续驻留，可从托盘菜单退出或重新打开控制台
- 没有固定默认密码：全新实例首次打开客户端时由用户自己创建本机访问密码；旧版随机 `console-password` 实例继续兼容，托盘菜单仍可复制该旧实例密码
- Cockpit 支持 English / 中文 / 双语三态切换，选择会保存在本机；首次打开按系统浏览器语言自动选择中文或英文。托盘菜单使用中英双语标签
- 客户端品牌图标、锁屏 Logo、托盘图标统一使用同一套节点 Harness 标识；`favicon.ico` 含 16/32/48/64/128/256 帧，避免标题栏小图标模糊
- Cockpit 会按硬件并发、内存与系统减少动态效果设置进入 eco 渲染档，关闭高成本毛玻璃/循环动效/指针涟漪；隐藏窗口时时钟停止刷新，降低后台占用

## 调试提示

- 查看构建摘要：`var/dist/allharness-windows/build-summary.json`
- 直接运行：`var/dist/allharness-windows/stage/allharness.exe version`
- 启动本地服务：`var/dist/allharness-windows/stage/allharness.exe serve --port 8790 --workspace <目录>`
- GUI 启动器立即失败时会弹 `MessageBoxW`；健康 tray 进程会驻留而 launcher 退出
- 客户端壳诊断日志在 `%LOCALAPPDATA%\AllHarness\client.log`；WebView2 用户数据在 `%LOCALAPPDATA%\AllHarness\WebView2`
- 若本机同时有 MSVC 与 MinGW，把 MSVC Build Tools 的 `vcvars64.bat` 从 PATH 探测中排除即可验证 MinGW 链路
- 不要重命名 stage 内的 `runtime/`、`app/`、三个启动器或 `WebView2Loader.dll` 之间的相对布局；启动器/客户端按自身目录定位它们
