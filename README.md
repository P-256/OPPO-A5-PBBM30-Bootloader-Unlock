<p align="right">
  <a href="README.en.md">English</a> |
  <a href="#中文">中文</a>
</p>

<a id="中文"></a>

# OPPO A5 PBBM30 RAM-only Bootloader Unlock

[![License: PolyForm Noncommercial](https://img.shields.io/badge/License-PolyForm_Noncommercial_1.0.0-yellow.svg)](LICENSE)

OPPO A5 `PBBM30`（eMMC / SDM450）的 RAM-only Bootloader 解锁研究项目。

项目从 PBAM00 的原始 RAM 解锁方案迁移到 PBBM30，在沿用原方案思路的同时，重新设计了 SBL 挂点、代码承载位置和 aboot 调用点补丁。

> 本项目仅用于本人持有或已获授权设备的 Bootloader 研究。解锁和回锁可能造成数据不可用、无法启动或设备损坏。执行前请确认设备来源、保存重要数据，并准备可恢复的官方固件。

## 使用范围

仅限OPPO A5 低配版（全网通）（设备型号为**PBBM30**）（即内存配置为3+32G），且目前运行系统固件版本为**A.29**的设备使用，更低版本固件不兼容，PBBT30（移动定制版）有待验证，非国行海外版类似机型（如：AX5、R15 Neo、realme 2/C1等）有待验证。

## 启动链

PBBM30 原厂启动链为：

```text
PBL -> SBL -> aboot/LK -> boot -> Android
```

本项目不直接修改启动分区，而是在 9008/Firehose 环境中把一份带钩子的 SBL 上传到 RAM，再由 RAM 中的 SBL 修改 aboot 的运行时代码。

最终持久状态由原厂 `set_main_unlock` 路径写入。临时 RAM 代码在断电后消失，但已保存的锁状态保留。

## PBAM00 原方案

### 设计目标

原方案希望在不修改 Flash 启动分区的前提下：

1. 通过 Firehose 把修改后的 SBL 和复制器放入 RAM。
2. 由 RAM 中的 SBL 修改即将运行的 aboot。
3. 调用原厂内部解锁接口。
4. 让原厂代码完成持久化。
5. 继续原启动流程，让 Android 正常启动。

### 基本流程

PBAM00 原方案的执行链如下：

```text
进入 9008
  -> Sahara / Firehose
  -> 上传 RAM SBL 和复制器
  -> 修改介质类型判断
  -> 修改 SBL 启动表
  -> 进入 RAM 钩子
  -> 修改 aboot 调用点
  -> 执行 aboot 包装器
  -> 调用原厂 set_main_unlock
  -> 继续正常启动
```

原方案的核心结构包括：

| 环节 | PBAM00 设计 |
| --- | --- |
| 介质类型适配 | 修改 `0x80247a4` 的读取函数，使 SBL 按预期介质类型继续 |
| SBL 挂点 | 修改启动表项 `+0x28`，指向 RAM hook |
| SBL hook | 位于 `0x805338c`，完成后跳回原启动函数 |
| aboot 外层调用 | `0x8f600f88 -> 0x8f609be8` |
| aboot 包装器 | `0x8f60f87c` |
| 状态设置 | 调用原厂 `set_main_unlock` |

包装器先调用原来的 keymaster 初始化函数。初始化失败时保留失败返回值，让 aboot 进入原错误路径；初始化成功后：

```c
read_device_info(device_info);
set_main_unlock(0, requested_state);
read_device_info(device_info);
return 0;
```

解锁时 `requested_state` 为 `1`，回锁时为 `0`。

## PBBM30 迁移困难

PBBM30 不能简单替换 PBAM00 的地址。原方案中的几个结构假设在 PBBM30 上不成立。

| 环节 | PBBM30 实际情况 | 最终修改 |
| --- | --- | --- |
| SBL `+0x28` 挂点 | 不能按原方案把它当作已验证回调指针，实际 hook 尝试未能正常启动 | 放弃 `+0x28`，改为修改 APPSBL 启动函数入口 `0x80430B0` |
| 大型零区 | `0x80548D0` 附近被大量数据指针引用，不是安全代码洞 | 改用实测可执行的小槽位 `0x804F7F8` 和 `0x804F698` |
| aboot 包装器位置 | 原来的 `0x8F60F87C` 位于活动函数内部 | 把包装器复制到 aboot 自己的 filesz 可执行零区 `0x8F6A7800` |
| 跨区执行 | 跨区跳转和暂存 DDR helper 均不可靠 | 让 stage 1 使用 SBL 自带 `memcpy`，把包装器复制到 aboot 内部 |
| aboot 调用点补丁 | 原 8 字节 `ldr pc` 跳板会改变 `lr`，还要手工重放被覆盖的 `cmp` | 改成原样的 4 字节 ARM `bl`，保留 `lr` 和原 `cmp/blt` |
| CPU 状态 | Thumb `bx` 到偶数地址会切换 ARM 状态；16 位 `pop` 不能恢复 `LR` | 恢复地址使用 Thumb 奇数位，或使用 `b.w`；使用 `pop.w {r0, lr}` |
| 零区边界 | 两个低地址槽之间隔着映射表，不能视为连续空白 | stage 1、stage 2、常量池、包装器源分别放入独立槽位，并逐字节检查边界 |

## 最终 PBBM30 方案

### 运行结构

最终方案保留了原项目的三个核心思想：

1. RAM-only SBL。
2. 介质类型适配。
3. 修改 aboot 调用点并调用原厂解锁 setter。

但挂点、执行载体和调用点补丁全部重新设计。

### 内存布局

| 地址 | 内容 |
| --- | --- |
| `0x80430B0` | APPSBL 启动函数入口，写入 `b.w 0x804F7F8` |
| `0x804F7F8` | stage 1，用 SBL 自带 `memcpy` 复制包装器 |
| `0x804F698` | stage 2，修改 aboot 调用点并恢复 SBL 启动函数序言 |
| `0x804F924` | stage 使用的常量池 |
| `0x8056540` | 92 字节 ARM 包装器的源位置 |
| `0x8F6A7800` | 包装器在 aboot filesz 零区的运行位置 |
| `0x8F60100C` | aboot keymaster loader 调用点 |
| `0x8F601010` | 原调用点返回地址 |
| `0x80430B4` | SBL 原启动函数序言之后，stage 2 恢复执行的位置 |

### 执行流程

```text
9008 / Firehose
  -> 上传带钩子的 SBL 和 copier 到 DDR
  -> copier 按 ELF PT_LOAD 段复制 SBL
  -> SBL 的 APPSBL 入口跳到 stage 1
  -> stage 1 将 92 字节包装器复制到 0x8F6A7800
  -> stage 2 将 0x8F60100C 改成 ARM bl 0x8F6A7800
  -> stage 2 重放原启动函数序言并跳回 0x80430B4
  -> aboot 执行到 keymaster loader 调用点
  -> 跳入包装器
  -> 原 loader 成功后调用 read_device_info / set_main_unlock
  -> bx lr 回到 0x8F601010
  -> 原 cmp/blt 和后续启动流程继续执行
```

### 包装器逻辑

```c
status = original_keymaster_loader();
if (status < 0)
    return status;

read_device_info(device_info);
set_main_unlock(0, requested_state);
read_device_info(device_info);
return 0;
```

包装器位于 aboot 自己的可执行 filesz 区域，因此不需要跨区调用暂存 DDR。调用点使用 4 字节 ARM `bl`，进入包装器时 `lr` 自然等于 `0x8F601010`，包装器返回后原 `cmp r0, #0` 和 `blt` 不需要改写。

### 解锁和回锁

解锁和回锁共用同一条启动链，只有状态值不同：

| 动作 | 状态值 |
| --- | ---: |
| unlock | `1` |
| relock | `0` |

两套 payload 只有包装器中的状态立即数字节不同。copier 相同。

## 使用

1. 解压完整资料包。
2. 运行「一键安装依赖和驱动.cmd」。
3. 手机进入全新的 9008 模式，仅连接目标 PBBM30。
4. 运行「一键解锁.cmd」或「一键回锁.cmd」。
5. 保持连接直到脚本完成，重启后检查启动属性。

解锁启动前需要输入 `UNLOCK`。回锁会显示风险警告并再次要求确认。

回锁前，必须恢复与当前方案匹配的 PBBM30 官方启动分区。脚本不读取或备份 `userdata`。

## 离线自检

在 `runtime` 目录运行：

```powershell
.\.venv\Scripts\python.exe -B .\run_action.py unlock --self-check
.\.venv\Scripts\python.exe -B .\run_action.py relock --self-check
```

在项目根目录验证 RAM 产物：

```powershell
python pbbm30_porting\verify_ram_assets.py
```

## 结论

PBAM00 原方案能够成立，依赖启动表中的特定回调结构、可执行零区和旧 aboot 调用方式。PBBM30 虽然保持相同启动链和原厂解锁接口，但这些结构假设不再成立。

最终方案通过以下组合恢复了解锁路径：

1. 从 SBL APPSBL 入口进入。
2. 使用分离的小代码槽完成 stage 1 和 stage 2。
3. 把包装器复制到 aboot 自己的可执行 filesz 零区。
4. 使用原样 4 字节 ARM `bl` 修改调用点。
5. 保留原 loader、返回地址和后续错误分支。
6. 调用原厂 `set_main_unlock` 完成持久化。

## 许可证

本项目采用 [PolyForm Noncommercial 1.0.0](LICENSE) 非商业许可证。完整条款见根目录 [LICENSE](LICENSE) 文件。

## 声明

本项目仅用于设备所有者或授权维修人员的研究与恢复工作。请遵守当地法律和设备使用协议。

原始解锁方案/脚本/文件 By 酷安@Dev裴月笙 PBBM30适配 By 酷安@儒雅的yy44 公益解锁文件，禁止倒卖盈利
