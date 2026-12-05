# E3 MTP ep0 最小补丁重放器（待集成审查）

## 范围与基线

- 固定上游：TeamWin/android_bootable_recovery，提交 `5c3d206a5eeb3d446bcda8248a405a4b278bab5c`（android-12.1）。
- `apply_recovery_patches.py` 运行时不访问网络、不调用 Git、adb 或编译工具；默认只检查。
- 仅修改 `mtp/ffs/MtpFfsHandle.cpp` 与 `mtp/ffs/MtpServer.cpp` 的三个代码块。
- 不修改 generic init、qcom rc、BoardConfig、MTP descriptors、legacy MtpDevHandle、UI 或 fstab。
- `fixtures/upstream/` 是上述提交的六份只读参考文件；下载时及每轮测试均核对 Git blob SHA1。来源 URL、SHA256 与大小见 `upstream_manifest.json`。
- 兼容导出的源码目录和已 checkout 的源码目录；根据六个文件的固定内容校验，不依赖 `.git/HEAD`。集成方应仍显式 checkout 固定提交，不把六文件相同误读为整个仓库版本已验证。

## 固定 SHA 的 Compat 行为

`MtpFfsCompatHandle.h` 声明 `start/read/write/receiveFile/sendFile` 的 override，但没有 `close()` override；对应 cpp 也没有 `MtpFfsCompatHandle::close`，并且没有调用 `io_setup()`。它继承本补丁修改的 `MtpFfsHandle::close()`。

因此构造时初始化 `mCtx=0` 是必需的：Compat 路径没有 AIO context，清理时应跳过 `io_destroy(0)`；普通 AIO 路径则有 context 才 destroy，随后置 0，重复 close 不再重复销毁。脚本会对 Compat 文件做固定 blob 校验，并额外检查“继承关系、没有 close、没有 io_setup”，将来上游结构改变时先终止预检。

## 三个最小代码修改

1. `MtpFfsHandle(int controlFd)` 添加 `: mCtx(0)`。
2. `MtpFfsHandle::close()`：guarded `io_destroy(mCtx)` 后置 0，关闭数据端点并 reset eventfd；删除本处 `closeConfig()`，保留 ep0（`mControl`）及原描述符。真正销毁 handle 时，其 `unique_fd` 成员仍会关闭 ep0；TWRP Disable_MTP 的 SIGKILL 路径由内核关闭所有进程 FD。
3. `MtpServer::run()` 的 start 失败分支仅 close 传输资源并 return；删除 open(ep0)、new handle、重复写 descriptors 的重建段。既有外层循环重试相同 handle；初次构造时的 descriptors 发布不变。legacy `MtpDevHandle::start()` 自己重开 `/dev/mtp_usb`，继续沿用。

标记：`E3_MTP_KEEP_EP0_V1`，每个被修改的 cpp 各一处。仅看到标记不算成功：脚本反向还原所有修改块，再核对整份原文件 blob，防止伪造标记或半坏补丁跳过检查。

本补丁有意不加入会话状态重置、初始 descriptor 失败重建、属性复位、定时 watchdog 或其他修复。其目标是缩小可恢复 MTP I/O 错误通过 ep0 last-close 影响整个 gadget 的范围；对真实硬件断开、USB 控制器异常和初次 descriptors 失败仍需要单独诊断。

## 用法

参数是 `android_bootable_recovery` 根目录，不是 E3 设备树根目录。

```text
python apply_recovery_patches.py --recovery-root PATH_TO_RECOVERY --check --diff
python apply_recovery_patches.py --recovery-root PATH_TO_RECOVERY --apply --json
python apply_recovery_patches.py --recovery-root PATH_TO_RECOVERY --check --json
python tests/test_apply_recovery_patches.py
```

- 默认与 `--check` 相同：只预检；零源码写入。
- `--apply`：全部六个输入预检通过后，才写两个 cpp；再次执行报告 `already_patched`，字节与 mtime 均不变。
- 文件使用 LF 或统一 CRLF 均可；保持每个文件原行尾。混合行尾终止预检。
- 未匹配基线、未知标记、重复/缺少原文块、缺少支持文件、符号链接输入、预检后并发修改均返回码 2。
- 单文件采用同目录临时文件与原子替换；第二文件写入失败时恢复本轮已写文件。若发现第三方在提交中改动已写内容，保留第三方修改并报告回滚冲突。
- 两文件不是文件系统级事务；进程被强杀或系统崩溃时可能只应用一文件。重放器支持从“其中一个 cpp 已是精确补丁版本”继续，且不跳过全量校验。建议集成在清晰的源码快照或独立 worktree 中。

## 本地验证

`tests/test_apply_recovery_patches.py` 是标准库 unittest，无第三方依赖、无需网络。测试临时副本创建在本独立目录，测试后清理；不会使用真实源码目录。

当前 22 项均通过，涵盖：固定 blob、最小写入范围、原文块断言、每文件幂等标记、源漂移零写入、Compat 继承防漂移、缺文件、伪标记、补丁篡改、部分应用续跑、LF/CRLF、模式保持、并发检查、第二文件失败回滚、CLI 检查/应用以及 C++ 清理代码形态。

这属于补丁工具和源码差异验证；本次没有执行 Android/C++ 编译、刷机或运行期验证。后续需按集成流程验证：AIO 与 `aio_compat` 两条路径、MTP 大文件/取消/拔插、启停 MTP、纯 ADB、sideload、fastbootd 模式切换，并确认无新增 UDC 重置循环。

## 上游参考

- https://github.com/TeamWin/android_bootable_recovery/blob/5c3d206a5eeb3d446bcda8248a405a4b278bab5c/mtp/ffs/MtpFfsHandle.cpp
- https://github.com/TeamWin/android_bootable_recovery/blob/5c3d206a5eeb3d446bcda8248a405a4b278bab5c/mtp/ffs/MtpFfsCompatHandle.h
- https://github.com/TeamWin/android_bootable_recovery/blob/5c3d206a5eeb3d446bcda8248a405a4b278bab5c/mtp/ffs/MtpFfsCompatHandle.cpp
- https://github.com/TeamWin/android_bootable_recovery/blob/5c3d206a5eeb3d446bcda8248a405a4b278bab5c/mtp/ffs/MtpServer.cpp
