# TB710FU 外屏在线试验

同一份带 `trial_api=2` 的内核支持接线前预选和接线后切换。默认接线仍使用自动路径。试验只影响本次接屏，不写启动配置。旧版 R20 可以用工具读取状态，无法使用这些新选项。

## 连接和回执

在电脑的仓库根目录运行 [tb710fu_dp_trial.py](../scripts/tb710fu_dp_trial.py)。需要 Python 3、OpenSSH 和已经配对的 SSH 主机别名，默认是 `tb710fu`。工具沿用主机密钥验证，不开新端口。每次只改一个管理员可写的 `kern.tb710fu_dp_trial` 值。内核工作线程负责硬件操作。

```powershell
$python = "$env:USERPROFILE\AppData\Local\Programs\Python\Python312\python.exe"
$dp = "scripts/tb710fu_dp_trial.py"
& $python $dp status
& $python $dp mirror --path gpio --phy-first --chunk 8 --timing 720p --rate 2700 --lanes 2 --on-connect --dry-run
```

- `status` 只读。加 `--dry-run` 只计算方案编号，完全不连接。工具默认把脱敏记录写在 `~/.tb710fu/dp-trials/`，也可用 `--out` 指定新文件。
- 正式测试建议用 `--receipt` 指向本次安装包的 `built.json`，核对其中的 `kernel_uuid`。即使未指定文件，切换前后也会核对首次读到的内核 UUID、选择器和回执序号。
- 写入时保持平板唤醒。默认使用 `sudo -n`，没有免交互权限时加 `--prompt`，在已登录的平板桌面确认管理员授权。工具不接收或保存密码。超时、拒绝或连接中断后先读 `status`，工具不会自动重发写入。
- `release` 关闭外屏输出并尝试归还已借用的资源，可在拔线后执行。若仍为 `restore_pending` 且 `held=1`，先查 `bus` 里的失败和恢复现场。驱动不会强清仍忙的总线、其他使用者的中断或未知 FIFO。
- `auto` 取消预选并恢复自动选择。已接屏时会重新尝试出图。拔线时只恢复选择器，旧回执仍可读。

## 先绕开首次自动尝试

若一次自动探测就会留下待恢复状态，下一轮从未接转接器、总线已释放的状态开始。以下各行是按现场选择的独立操作。切换试验会停止上一项输出。

```powershell
& $python $dp status
& $python $dp dpcd --path gpio --phy-first --chunk 8 --on-connect --prompt
```

看到 `armed` 再接线。此时还没有新的硬件结果。预选只在 HPD 拉高且 DP 通道分配有效时生效，接线前可以再次预选覆盖，或用 `auto`、`release` 取消。拔线、方向或有效路由改变会清除已生效的手动方案。若显示 `armed-restore-pending`，预选已经登记，旧资源仍待恢复，不能视为换路成功。

接好后再读 `status`，核对新 `seq`、`plan` 和 `done=1`。若 DPCD 可读，就在同一路径上向后测试。每条命令都会从头执行到指定阶段，需带齐希望保留的参数。

```powershell
& $python $dp status
& $python $dp edid    --path gpio --phy-first --chunk 8 --prompt
& $python $dp train   --path gpio --phy-first --chunk 8 --prompt
& $python $dp pattern --path gpio --phy-first --chunk 8 --prompt
& $python $dp mirror  --path gpio --phy-first --chunk 8 --prompt
& $python $dp release --prompt
& $python $dp auto    --prompt
```

## 按故障阶段切换

| 当前现象 | 可选操作 | 如何判断 |
| --- | --- | --- |
| 无 HPD 或通道分配 | `status` 查看 `hpd`、`orient`、`pin`、`lanes`、`sleep`、`host` | 接线、方向和唤醒状态先要有效。预选可以提前登记 |
| SE3 首读后忙 | `survey` 检查总线，`identify --policy wait`、`identify --policy early`、`identify --policy spaced` 分别测芯片识别 | 对照 `post_read`、`first_busy`、`fail_state`、`recovery_state` 和实际完成数 |
| GENI 仍未识别 | 总线空闲后试 `identify --path gpio`，再试 `route --path gpio` | `identified` 表示识别通过，`routed` 表示开关校验通过。两者都应收尾 |
| DPCD 没回复 | `dpcd` 比较 `--path inherited`、`geni`、`gpio`，分别加减 `--phy-first`，以 `--chunk 8` 或 `4` 重读 | `stage=2` 及有效的 `caps`。只收到部分数据时不能开始训练 |
| EDID 失败 | `edid --chunk 4`，仍失败时对同一路径试 `train --timing 480p` 或 `pattern --timing 720p` | 指定时序显示 `edid=0 blocks=skipped/-`。只供已知支持该时序的显示器试验 |
| 训练失败 | `train --rate 2700 --lanes 2 --timing 720p`，或降低速率和时序 | 分别查每档的 `cr`、`eq`、`st`、`err`、`phy_fail`。固定档位不会静默降档 |
| 训练通过仍无画面 | 先 `pattern` 检查硬件测试图，再用相同链路参数 `mirror` 检查桌面镜像 | 测试图看 `bist=1`。镜像看 `scanout=1`、实时 `active=1`、`frame_delta` 和 `video_fail`。两者都要目视确认 |

## 选项与边界

- `--policy normal` 是正常收尾。GENI 专用的 `wait` 将单次收尾等待从约 0.2 ms 放宽至 2 ms。`early` 另允许在本次单字节读取的 RX 中断先到时，暂存唯一一个 FIFO 字并等待命令成功完成。`spaced` 再增加约 100 µs 的事务间隔。恢复时使用同一策略。
- `--path inherited` 不改 SBU 开关，`geni` 使用原生 SE3，`gpio` 显式借用空闲引脚。手动试验默认 `geni`。从 `dpcd` 起可选 PHY 优先顺序以及 16、8、4 字节 DPCD 能力和 EDID 分块。分块不改变训练寄存器访问长度。
- 从 `train` 起可选 1620、2700、5400 Mbps 每通道速率，1、2、4 条通道，以及 480p、720p、1080p 的 60 Hz 测试时序。默认依据 EDID 并在设备能力内尝试速率。手动指定时序仍需有效 DPCD、通道数、带宽和训练结果。不会绕过 USB、PHY 或 DPU 的占用检查。
- `survey` 至 `train` 在记录结果后停止，查看 `evidence` 的完成阶段。`pattern` 和 `mirror` 成功后保留输出，此时 `held=1` 可以是正常的路由占用。停止后仍为 `held=1` 才表示未归还。
- `seq` 区分尝试，`bus_seq` 标识总线记录来源。仅执行释放或被旧占用挡住时，历史总线详情不会变成一次新传输。现场五项依次为引擎状态、主中断、次中断、发送和接收 FIFO 状态。八页 `trace` 记录 AUX 操作、地址、长度和中断，不含 EDID 原始内容。
- `stage-reached` 只说明软件已到目标阶段。系统显示器数量、帧计数变化和用户看到的外屏画面是独立证据，硬件镜像不要求系统枚举出第二个桌面。
