# SR7420 内存回收方案 3：SE hash 128 MiB → 16 MiB（fail-closed）

日期：2026-12-17

本文记录 SR7420 / ZX279133 在已有方案 1（`ath12k` `sr7420_mem_mode=1 sr7420_no_caldb=1`）与方案 2（`stock-wifi-woe@bbe00000` 66 MiB）基础上，安全回收 SE hash 预留尾部 112 MiB 的实现与实测结论。

## 结论

- 方案 3 已通过冷重启全链路实测核验。
- Linux `MemTotal` 从方案 1 + 2 的 `768960 kB` 提升到 `883428 kB`，多回收 `114468 kB`，约 `111.8 MiB`。
- U 盘 `/dev/sda1` 始终保留完整 128 MiB 的原 `board.dtb` 与旧内核；只有新内核在早期硬件排空检查、SE 寄存器钳制和回读全部通过后，才会在内存中把 SE hash 预留缩为 16 MiB。任一检查失败都保留完整 128 MiB（fail-closed）。
- 双核 `0-1`、双频 AP、5 GHz WOE TX/RX、`fw4 flowtable ft`、`CMA_FAILS=0`、`FAULTS: NONE` 均通过。

## 硬件与 DMA 排空证据

原厂 `np.ko` 的反汇编确认：

- SE 对 DDR 的访问只作为 NPPT DMA-to-AXI 的读客户端（`se rd cnt`），没有 SE 写通道；SE hash 表由 CPU 写 DDR。
- NPPT AXI 计数器：
  - `0x19038130`：`rdse req/rev`（低/高 8 位）
  - `0x19038140`：全局 `rdreq/rdrev`
  - `0x1903815c`：全局 `wrreq/wrrev`
  - `0x19038160`：全局 `wrdone`
  - `0x19038098`：AXI/FIFO 状态与错误位
  - `0x190380c0..0x190380dc`：各 NPPT 读/写/老化队列在途计数

实机在 XMAC 停机前、停机后和 IDM 观察期结束三个阶段均读到：

- `ekey_busy=0`，`ppu_empty=1`
- 哈希请求/响应相等，SE NPPT 读请求/响应相等
- 全局读、全局写请求/写响应/写完成计数相等
- 所有 NPPT 在途计数为 0
- AXI `bresp/rresp` 错误位为 0，FIFO 均为空

这证明交接点不存在仍在进行或将来会写回被回收区间的 SE/SMMU1 DDR 事务。

## fail-closed 实现

早期汇编在 `sr7420_warm_quiesce` 中（MMU off）完成：

1. 检查 `SRWARMQ1 stable=1` 和时钟门控。
2. 检查 PPS `ekey_busy=0`、PPU empty。
3. 检查 SE hash 请求与响应计数相等。
4. 检查 NPPT SE 读请求/响应、全局读/写/写完成计数平衡。
5. 检查 AXI/FIFO 状态位：错误位 0、empty 位 1。
6. 检查所有 NPPT left-count 寄存器为 0。
7. 钳制 `SE_ALG_HASH_DEPTH0/1=0`、`BULK[8:1]=0`、`SMMU1[0..7]=0`、`DIR_TBL_DEPTH=0`。
8. 回读确认全部为 0，并确认钳制后请求/写完成计数没有增长。
9. 只有全部检查通过，才把 `SRSEFC01` 记录 status 置 1；否则 status=0 且记录 fail_stage。

`setup_machine_fdt()` 在 FDT 仍可写、尚未计算 CRC 和注册预留区前，通过 `early_ioremap()` 读取 `SRSEFC01`。仅当 magic/status/fail_stage 均正确，且找到 base=`0xac400000`、size=`128 MiB` 的 `reg` 属性时，才把该 16 字节 `reg` 属性原地改为 16 MiB。否则完全不改 FDT。

`npu.ko` 的 `zx279133_se_hash_restore()` 在 `se_hash_size < 128 MiB` 时不再写回保存的 128 MiB SE 寄存器映射，避免回滚或 unprepare 时重新武装越界映射。

## 实机核验摘要

冷重启后的核验记录：

- 核验使用一次冷重启后的新启动实例（启动 UUID 已从公开文档省略）
- `SRSEFC01 status=1 fail_stage=0`
- `clocks=0x00001fd7`，`ekey_busy=0`，`ppu_empty=1`
- `hash_req/hash_rsp=151/151`
- `rdse=151/151`，全局读 `185/185`，写请求/响应/完成 `23/23/23`
- `monitor=0x000003ff`，`leftcnts_or=0x00000000`
- 钳制后 SE bulk/depth/SMMU1/DIR 回读全 0
- U 盘 `boot.sha256` 与 `device.sha256` 全部 OK
- `MemTotal=883428 kB`，`MemAvailable=504192 kB`，`CmaFree=27192 kB`
- `cma_alloc_fail=0`
- 双 AP `phy0-ap0=up`、`phy1-ap0=up`
- `rx_en=1`、`rx_started=1`、`quarantined=0`、`stop_fault=0`、`hw_programmed=1`
- `fw4 flowtable ft` 包含 LAN1–3 与双频 AP
- 4 秒空载 CPU `1.37%`
- `FAULTS: NONE`

## 安全边界

- U 盘 `/dev/sda1/Image`、`boot.sha256`、`bundle-sha256`、`board.dtb`、`device.sha256` 均未改动。
- 旧内核或任何 fail-closed 失败路径看到的仍是完整 128 MiB SE hash 预留。
- 受保护的 `/etc/modules.d/30-zte-npu` 与原版 `npu.ko` 备份均未改动。
- 发布版不包含原始诊断日志、个人路径、设备序列号、MAC、密码或私有配置。
