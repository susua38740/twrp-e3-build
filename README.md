# TWRP E3 Recovery

本仓库通过 GitHub Actions 的 `Build TWRP` 工作流构建 Meizu E3（M1851Q / `e3`）Recovery。

## 修复内容

- 使用 `device_tree/rootdir/etc/twrp.fstab` 作为 TWRP `/etc/recovery.fstab`；Android first-stage 使用的 `fstab.qcom` 保持独立。
- 恢复分区使用设备日志确认的 eMMC 节点；`/data` 仅定义一条 F2FS 记录，并设置 `TW_SKIP_ADDITIONAL_FSTAB := true`，避免 vendor fstab 的重复 `/data` 条目改写 TWRP 状态。
- 配置可选的 MicroSD 与 USB-OTG 存储条目，并从擦除列表隐藏可移动介质。
- 保持 configfs/FunctionFS USB 流程，移除不存在的 legacy `android_usb` 写入；在 Recovery configfs 启动时将现场确认的 MSM USB wrapper `power/control` 设为 `on`。
- 在云端固定 `android_bootable_recovery` 到 `5c3d206a5eeb3d446bcda8248a405a4b278bab5c`，运行 `tools/mtp_fix_implementation` 的离线测试和 SHA 校验补丁器后再编译。

## 构建与测试

工作流默认把设备树放在 `device/meizu/e3`，构建目标为 `adbd recoveryimage`。在 GitHub Actions 页面选择 `Build TWRP` 并运行 `workflow_dispatch`；构建镜像从 Actions artifact 下载。外发 Release 可通过 `make_release` 单独控制。

在本地运行 MTP 补丁器测试：

```sh
python3 tools/mtp_fix_implementation/tests/test_apply_recovery_patches.py
```

这些测试验证补丁器、固定源码 blob 与文本改动范围；不替代 Android 全量编译或设备运行期验收。外置 MicroSD/OTG 设备节点仍应在插入介质后用设备日志确认。
