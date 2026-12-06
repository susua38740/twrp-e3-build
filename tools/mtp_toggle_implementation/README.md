# E3 MTP 启停候选补丁（硬件反馈修订，待重新编译验收）

首轮云构建 run `47627467717` 已完成 Android 编译、镜像来源/内容复核和仅 recovery p10 写入。首启 MTP 未通过：设备侧在 `ffs.mtp` 实例建立前挂载 FunctionFS，本内核实际返回 `No such file or directory`；另外 configfs `readlink` 返回相对路径，旧 `HasLink` 的绝对文本比较使已恢复的 ADB-only 仍被误判超时。当前修订在设备 fs mount 前创建实例，`HasLink` 先确认 symlink，再比较 actual/expected 两个成功 `realpath` 的规范目标。错误 function/gadget、悬空目标、非 symlink 均不通过。修订版云镜像与连续启停真机验收待完成。

本目录独立于 `../mtp_fix_implementation`。旧 ep0 工具及其 fixtures 保持原样；本工具保留其 `E3_MTP_KEEP_EP0_V1` 改动，并追加有限的 E3 USB 启停候选。默认只预检，零源码写入；`--apply` 才写 recovery 源码。

## 固定输入与输出范围

上游固定为 TeamWin/android_bootable_recovery `5c3d206a5eeb3d446bcda8248a405a4b278bab5c`。`fixtures/upstream/` 的 11 份文件均核对完整 Git blob，清单记录 URL、blob、SHA256 和字节数。fixture 由本地已存在的 reference 副本导入，读取后重新校验，未把文件夹名称当版本证据。额外只读 `twrpMtp.cpp` 的 blob 为 `d636580702c8165e0ad0eb5666794f4665584169`，精确约束 fork 失败返回 0、子分支 `_exit(0)`、父分支返回正 PID 的契约。

补丁器对每份完整文件只接受三种精确状态：固定上游、该文件精确旧 ep0 V1、当前完整组合候选。无模糊 hunk、无仅靠 marker 跳过检查；任意未约定源漂移在全量预检阶段终止。允许逐文件部分应用续跑，保持 LF/统一 CRLF、文件 mode，重复应用不写文件或变更 mtime。

最多修改五份 recovery 源文件：

| 文件 | 候选变化 |
|---|---|
| `etc/init.rc` | 单个通用 configfs none 清理动作补清 MTP ready/f2，固定 `state=none`；随后 E3 ACK-only 动作 |
| `partitionmanager.cpp` | `lifecycle=1 && configfs=1` 的 MTP 启停分支、独立 generation/ACK/实际状态等待、确切 PID 回收、ready 后启用 UI、失败恢复 adb-only |
| `mtp/ffs/MtpServer.cpp` | 保留旧 ep0；报告 descriptor/start 错误及驱动 start 成功 |
| `mtp/ffs/mtp_MtpServer.cpp` | E3 ep0 打开失败报告；descriptor 错误后结束 fork 子进程 |
| `mtp/ffs/MtpFfsHandle.cpp` | 仅精确旧 ep0 改动；输入已是旧 ep0 时完全不再写此文件 |

`MtpDescriptors.cpp` 及四份支持头/实现只作为完整 blob 约束，不修改。工具不写设备树、GUI、workflow，也不运行网络、Git、ADB、fastboot 或编译命令。`import_fixtures.py` 仅是从本地 reference 导入的工具，不参与正常 patch apply。

## 设备 rc 配合契约

1. E3 的 `on init` 固定 `setprop sys.usb.e3.lifecycle 1`；其他设备不设置或设置 0 时，C++ 继续原路径。`sys.usb.configfs` 仍需为 1。此 opt-in 在一次 recovery 启动中保持固定。
2. ffs.mtp 在启动期挂载一次；必须在同一个 fs 动作内先创建 `/config/usb_gadget/g1/functions/ffs.mtp`，再 mount FunctionFS。`config=mtp,adb` 不重复 mount。保持当前已验证的控制器、FunctionFS 名称/权限。
3. 删除设备 qcom 中独立 `config=none` 清理，避免在通用完成应答后再迟到删链接。通用 none 对所有 direct-none 调用者继续生效，未把 sideload/fastboot 等旧调用者 gate 掉。
4. E3 的 `config=mtp,adb && configfs=1 && lifecycle=1` 动作创建 ffs.mtp function 并启动 adbd；不能让 ADB 的启动再依赖 MTP 描述符成功。
5. 唯一最终 MTP 绑定动作同时要求 `adb.ready=1 && mtp.ready=1 && config=mtp,adb && configfs=1 && lifecycle=1`，在同一动作中创建 f1/f2、设置 PID/configuration、绑定 UDC、写 state。
6. 通用 adb-only 规则继续复用，不复制一套设备 ADB-only 动作。C++ 检查其真实链接、UDC、ready、service 后才报告成功。

## generation / ACK 顺序

C++ 两个 E3 GUI 操作用同一 mutex 串行，按顺序提交：

```text
若旧 teardown_req=1：有限等待该请求被消费，不覆盖旧 gen
生成唯一 teardown_gen（PID + steady-clock ns + sequence）
set teardown_gen=GEN
set sys.usb.config=none
set teardown_req=1
等待 teardown_ack=GEN && teardown_req=0 && NoneComplete()
```

通用 none **仍由原 `config=none && configfs=1` 触发**，动作顺序为 UDC none、stop adbd/fastbootd、清两 ready、删 f1/f2、固定 state none。ACK 动作只以 `teardown_req=1 && configfs=1 && lifecycle=1` 触发，只有两条命令：`ack=${gen}`，最后 `req=0`。它不设置 config，不触发第二轮清理，不转发请求。

ACK 条件有意不包含 `config=none`：Android 的多属性触发器会在任一列出的属性变化时匹配。若同时列入 config，none 事件可能已看到 req=1，导致同一请求被 none 事件和 req 事件各 ACK 一次。测试内保留该反例。generation 自身同样不列为触发条件。

ACK 是 init 命令队列的屏障，不代表每条命令成功。C++ 额外验证 config/state 确为 none、adbd/fastbootd stopped、ADB ready=0、实际 UDC 空/none、f1/f2 均不存在。旧 MTP 还活着时可能迟到写 ready，故准确停止并 reap 后再次清 mtp.ready；不会在旧进程退出前把清零当成新一轮成功。

任何 pending 请求超时后不会在 C++ 中强行 `req=0` 或覆盖 generation。下一轮先等待它消费；如果 init 一直未执行请求，记录失败并保持有界退出，不启动一个随后会被迟到 none 动作拆掉的新 gadget。独立 timer watchdog 是设备侧后续救援设计，本补丁未额外塞入常驻守护进程。

## PID、启动成功与失败恢复

- 子进程清理先 `waitpid(exact_pid, WNOHANG)`，确认仍是本进程子 PID 才 SIGKILL，之后继续精确非阻塞 reap；EINTR 在单调时钟 deadline 内重试。成功/`ECHILD` 才清 PID，超时保留确切 PID，不再 `waitpid(0)`。
- 单步 USB 转换 deadline 5 秒，子进程退出 deadline 2 秒；20ms 是检查间隔，判定由 ACK/状态/进程条件决定，不是增加固定 sleep 等硬件碰巧完成。
- `mtp_start_status` 为 `starting / ep0_error / descriptor_error / start_error / started`；`started` 只在 `mHandle->start()` 返回成功后发布。start_error 允许保 ep0 的外循环重试到总启动 deadline；ep0/descriptor_error 或子退出会提早失败。
- 父进程等待子仍活着、driver started、双 ready、真实 f1/f2 目标、UDC 绑定及 config/state 全部正确，之后才置 `tw_mtp_enabled=1`、发送 storage。这里不检查主机 USB configured、Windows 枚举或 PC 文件访问，不把已接电脑作为驱动启动条件。
- AIO `MtpFfsHandle::start()` 调用 `openEndpoints()`、分配 buffer、`io_setup()` 和 `eventfd()`，没有用户空间显式等待主机枚举。Compat `start()` 的 ioctl ENODEV 最多重试 10×100ms，之后仍返回 0。端点以 `O_RDWR` 打开而非 `O_NONBLOCK`；缺少这台设备精确 4.19 `f_fs.c` 时，不能从用户空间代码证明 open 永不阻塞。5 秒是候选策略，真机有线/无主机两种状态均需验证；若子进程阻塞，父端有界 timeout 和精确 PID 清理路径仍负责退出，内核不可中断睡眠则会保留 PID 并报超时。
- 启用失败先通过新的 teardown 屏障解绑，停止确切子 PID、清 ready，进入 adb-only 并等待其真实就绪；启用返回 false，UI 维持 disabled。若 init/UDC 无法在 deadline 内清理，错误如实返回，不用 state 字符串掩盖。
- lifecycle 未启用的原 Enable/Disable 主体完整保留；通用 none 增补清理是唯一非 E3 条件下也存在的 rc 变化。

## 独立 timer 救援接管契约

本补丁只提供协作属性，不创建常驻 watchdog。设备侧 timer 到期先设置 `sys.usb.e3.rescue=1`，等待 `sys.usb.e3.transition` 为 `idle` 或明确的初始空值，再处理 pending req、发布自己的新 gen/none/req 并等待 ACK+实际清理，之后才可进入 adb-only。救援保持 rescue=1 直到主机审阅后显式 release。

C++ 在 mutex 内检查 rescue，RAII 发布 transition=busy 后再次读取 rescue；所有退出路径析构发布 idle。这样 watchdog 已看到 idle 时晚到的 GUI 调用会在发布任何 gen/config 之前退出。所有 Wait 观察 rescue 并取消；RequestNone 入口、生成新代前和每项请求发布前重查，MTP/ADB 配置前重查，RestoreAdb 在 rescue=1 时直接返回 false。启动等待被接管取消后仍精确、有界回收新子 PID，然后释放 busy；新 Enable/Disable 在 rescue=1 时只返回 false，不落到旧路径。普通启动时 rescue 空/0 不改变行为。

跨进程接管以 watchdog 等待 idle 为前提；timer 不应在 transition 仍 busy 时抢写 generation/config。若 busy、pending req 或实际 none 条件始终未达成，记录并停在故障状态，不能凭 ACK 字符串强行宣告已恢复。

## init 语义证据及限制

为核实同值 property_set 与队列语义，保存了 AOSP platform/system/core `android-12.1.0_r4`，解析到提交 `dcd1f1aae4eee33c8556018558c82f69e2e0a5f2` 的三份源码及完整哈希，见 `reference/aosp_init/manifest.json`：

- `property_service.cpp`，blob `2d67bf5d77229555db11042fee531f5e0a621a03`：`PropertySet()` 没有值相等时提前返回；update/add 后调用 `PropertyChanged(name,value)`。
- `action_manager.cpp`，blob `b45f5cd1871e112044387e9cfefeb7dc7deaee71`：property change 入 FIFO；同一事件选择动作后逐命令完成当前动作，再处理后续事件。
- `action.cpp`，blob `1e998aeeb75bb3482e162dbfc483e078c070cd40`：触发事件本身使用事件值，其他条件读当前属性；属性参数在命令调用时展开。

上游来源：

- https://android.googlesource.com/platform/system/core/+/refs/tags/android-12.1.0_r4?format=JSON
- https://raw.githubusercontent.com/aosp-mirror/platform_system_core/dcd1f1aae4eee33c8556018558c82f69e2e0a5f2/init/property_service.cpp
- https://raw.githubusercontent.com/aosp-mirror/platform_system_core/dcd1f1aae4eee33c8556018558c82f69e2e0a5f2/init/action_manager.cpp
- https://raw.githubusercontent.com/aosp-mirror/platform_system_core/dcd1f1aae4eee33c8556018558c82f69e2e0a5f2/init/action.cpp

**这三份是明确固定版本的语义参考，不是 run47600182891 中 init 二进制的精确源码，也不是真机观测。** 固定 recovery SHA 不等于固定 system/core revision；集成前仍应比对实际 manifest 中 init 来源，离线构建/真机验收则是下一阶段。本地事件队列模型只检查这一已说明前提下的契约，包括同值 none 重放、旧 ACK、不消费 timeout、重复触发反例、命令失败后实际状态仍拒绝成功。未读取设备 kernel f_fs.c，未宣称一次挂载复用已获硬件验证。

## 使用、共存与回滚

在独立 recovery checkout 使用；工具拒绝把自己的 bundled fixtures 当 apply 目标。

```sh
python3 -B tools/mtp_toggle_implementation/apply_recovery_patches.py --recovery-root /path/to/bootable/recovery --check --diff
python3 -B tools/mtp_toggle_implementation/apply_recovery_patches.py --recovery-root /path/to/bootable/recovery --apply --json
python3 -B tools/mtp_toggle_implementation/apply_recovery_patches.py --recovery-root /path/to/bootable/recovery --check --json
python3 -B -m unittest discover -s tools/mtp_toggle_implementation/tests -v
```

旧工具可以先完成 ep0 check/apply/check，再运行本工具；也可从裸上游直接运行本工具，输出会带同一精确 ep0 V1。**组合补丁之后，用本工具做后验检查**：旧工具只认可旧六文件状态，会有意把新增 MtpServer 错误传播代码判为源漂移。不要改旧工具去跳过其约束。

每个 apply 在写前重新核验全部输入快照；中途普通异常会回滚本轮已写文件，第三方并发编辑不会被覆盖。进程强杀/宿主崩溃仍可能留下逐文件部分状态，重跑可精确认出后继续。用于发布前应保留独立 worktree/原件；回滚源改动应按这五个明确文件回到固定上游或旧 ep0 快照，不涉及 fstab、boot/misc、设备数据。真机镜像回滚、独立 timer 救援和人工物理救援由集成方预置后再测试，本轮未生成/刷入新镜像。

## 本地验证

当前 45 项测试通过，其中一项在精确名称 `Ubuntu2004` 的 WSL 中用 g++ 9.4、`-std=c++14 -Wall -Wextra -Werror` 编译并执行 host stub。新增真实 POSIX 临时目录测试，编译精确 HasLink 函数，覆盖绝对链接、两种相对链接、错误 function/gadget、悬空目标和普通目录；host stub 同时覆盖相对链接完整启停及冷启动一次 Enable 失败后一次 Disable 的有限回退计数。该 stub 插入原始固定 forkserver、新增 helper/Enable/Disable，只有 clock 改为确定性假时钟，所有属性、端点和 PID 均为 fake；覆盖 fork 失败/子分支退出、精确 PID、EINTR、kill 错误/退出超时、启动错误/子退出、重复启停、预先 rescue、busy 发布瞬间接管、Wait 中取消和后续调用 guard。它不构建 Android/recovery，也不验证 Android 库链接或真实内核端点。

其他测试覆盖十一文件固定 blob、五文件改动范围、LF/CRLF、幂等/mtime、旧 ep0 完整/部分共存、标记伪造/篡改/任意漂移/缺文件/符号链接、预检并发、第二文件写失败回滚和并发保留、CLI 默认零写入/显式 apply、descriptor/start 状态位置、UI 成功门槛、init 队列屏障/错误/超时/重复触发。

本地 `--check --json` 对指定 reference 完整十一输入通过，`source_files_written=0`。测试的 apply 和 host stub 源码/二进制仅在本目录内临时副本执行并自动清理。此处本地回归本身不访问手机、不触发 Android 构建或发布；首轮 Android 编译与真机失败现场见开头，当前修订仍待独立新镜像验收。
