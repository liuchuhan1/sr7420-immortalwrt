# SR7420 内存回收方案 3（SE 哈希预留从 128 MiB 缩至 16 MiB）

2026-12-17 · ZTE SR7420 / ZX279133 · ImmortalWrt Linux 6.18.60

在方案 1（`ath12k` 内存模式 1，禁用独立 CALDB 分配）和方案 2（Wi-Fi WOE 预留 66 MiB）的基础上，方案 3 将 SE 哈希预留的 112 MiB 尾段交还给 Linux。实测 `MemTotal` 从 `768960 kB` 升至 `883428 kB`，净增约 111.8 MiB。

## 启动与回滚设计

U 盘保留原内核和完整的 128 MiB `board.dtb`。实测先重启进入原厂 Linux 5.4.196，再用主机脚本经 `kexec` 加载候选内核和这份 DTB。新版 `npu.ko` 已部署到 USB 根分区，候选内核以独立文件归档。默认 U 盘启动入口仍指向原内核，使用该入口会保留完整的 SE 哈希区域。

1. `sr7420_warm_quiesce` 检查 XMAC 停机后的 IDM 稳定性、时钟、PPU 空闲状态和 SE 哈希请求与响应计数。
2. 检查 NPPT 全局读写计数、写完成计数、SE 读在途计数和 AXI/FIFO 状态。通过后钳制 SE 哈希 bulk、深度和 SMMU1 映射，并回读寄存器与相关计数。`SRSEFC01` 记录该次门控的结果。
3. `setup_machine_fdt()` 在注册预留区前检查交接记录及原始 `reg` 属性。验证通过时，只修改内存中的 DTB，将 `0xac400000` 处的 128 MiB 预留缩为 16 MiB。设计的回退路径保留完整预留。
4. 驱动的 `zx279133_se_hash_restore()` 只在预留至少为 128 MiB 时回写保存的硬件映射。16 MiB 路径保留当前有界映射，并清理驱动的相关软件状态。

## 单台设备实测

| 项目 | 观测值 |
| --- | --- |
| 早期交接 | `SRWARMQ1 stable=1`，`SRSEFC01 status=1 fail_stage=0` |
| SE 与 PPU | `ekey_busy=0`，`ppu_empty=1`，哈希请求与响应 `151/151` |
| NPPT DMA | SE 读 `151/151`，全局读 `185/185`，全局写请求、响应与完成 `23/23/23` |
| AXI/FIFO | `monitor=0x3ff`，所读在途计数的按位或为 0。钳制后映射读回为零，复查计数保持稳定 |
| 内存 | SE 预留 `0xac400000..0xad3fffff`（16 MiB），`MemAvailable=504192 kB` |
| 系统状态 | CPU `0-1`，双频 AP 在线，5 GHz WOE TX 已编程且 RX 已启动，`fw4 flowtable ft` 已加载 |
| 健康检查 | `cma_alloc_fail=0`，启动日志未检出核验器所匹配的内核异常 |

AXI 结论适用于交接时的采样窗口和所读通道。原厂诊断把 SE 列为 NPPT 读客户端，已分析的哈希表写入路径使用 CPU。实测覆盖重启到原厂后的受控 `kexec` 和驱动启动。独立断电自启、实机故障注入、驱动卸载回滚和双向流量吞吐仍待验证。
