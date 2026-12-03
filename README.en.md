<p align="right">
  <a href="README.md">中文</a> |
  <a href="#english">English</a>
</p>

<a id="english"></a>

# OPPO A5 PBBM30 RAM-only Bootloader Unlock

A RAM-only Bootloader unlock research project for OPPO A5 `PBBM30` (eMMC / SDM450).

The project migrates the original PBAM00 RAM unlock approach to PBBM30. It keeps the original design direction while redesigning the SBL hook point, the code carrier, and the aboot callsite patch.

> This project is intended only for Bootloader research on devices you own or are authorized to test. Unlocking and relocking may make data unavailable, prevent the device from booting, or damage the device. Before proceeding, verify that the device is authorized, preserve important data, and prepare recoverable official firmware.

## Scope

This package is limited to the base OPPO A5 full-network model, device model **PBBM30**, with 3+32 GB memory, running system firmware **A.29**. Lower firmware versions are not compatible. PBBT30 (the carrier-customized model) remains to be validated. Similar non-China or overseas models, such as AX5, R15 Neo, realme 2, and C1, also remain to be validated.

## Boot Chain

The stock PBBM30 boot chain is:

```text
PBL -> SBL -> aboot/LK -> boot -> Android
```

This project does not directly modify boot partitions. In 9008/Firehose mode, it uploads an SBL with hooks to RAM. The RAM-resident SBL then modifies the runtime code in aboot.

The final persistent state is written by the stock `set_main_unlock` path. The temporary RAM code disappears after power-off, while the saved lock state remains.

## Original PBAM00 Approach

### Design Goals

The original approach aimed to perform the following without modifying Flash boot partitions:

1. Upload the modified SBL and copier to RAM through Firehose.
2. Use the RAM-resident SBL to modify the aboot image that will run next.
3. Call the stock internal unlock interface.
4. Let stock code complete persistence.
5. Continue the original boot flow and let Android start normally.

### Basic Flow

The original PBAM00 execution flow was:

```text
Enter 9008
  -> Sahara / Firehose
  -> Upload the RAM SBL and copier
  -> Patch the storage-medium type check
  -> Modify the SBL boot table
  -> Enter the RAM hook
  -> Modify the aboot callsite
  -> Execute the aboot wrapper
  -> Call the stock set_main_unlock
  -> Continue normal boot
```

The core components of the original approach were:

| Stage | PBAM00 design |
| --- | --- |
| Storage-medium adaptation | Patch the getter at `0x80247a4` so SBL continues with the expected medium type |
| SBL hook point | Modify boot table entry `+0x28` to point to the RAM hook |
| SBL hook | Located at `0x805338c`; jumps back to the original boot function when complete |
| aboot outer call | `0x8f600f88 -> 0x8f609be8` |
| aboot wrapper | `0x8f60f87c` |
| State setting | Call the stock `set_main_unlock` |

The wrapper first calls the original keymaster initialization function. If initialization fails, it preserves the failure return value so aboot enters the original error path. If initialization succeeds:

```c
read_device_info(device_info);
set_main_unlock(0, requested_state);
read_device_info(device_info);
return 0;
```

`requested_state` is `1` for unlock and `0` for relock.

## PBBM30 Migration Difficulties

PBBM30 could not be supported by replacing the PBAM00 addresses only. Several structural assumptions from the original approach did not hold on PBBM30.

| Stage | Actual PBBM30 condition | Final modification |
| --- | --- | --- |
| SBL `+0x28` hook | It could not be treated as a verified callback pointer as in the original approach; the actual hook attempt did not boot normally | Abandoned `+0x28` and changed the APPSBL boot function entry at `0x80430B0` |
| Large zero region | The area around `0x80548D0` is referenced by many data pointers and is not a safe code cave | Used the tested executable slots at `0x804F7F8` and `0x804F698` |
| aboot wrapper location | The original `0x8F60F87C` is inside an active function | Copied the wrapper into aboot's own executable filesz zero area at `0x8F6A7800` |
| Cross-region execution | Cross-region jumps and the staged DDR helper were unreliable | Used SBL's built-in `memcpy` in stage 1 to copy the wrapper inside aboot |
| aboot callsite patch | The original 8-byte `ldr pc` trampoline changed `lr` and required manually replaying the overwritten `cmp` | Replaced it with an original-style 4-byte ARM `bl`, preserving `lr` and the original `cmp/blt` |
| CPU state | A Thumb `bx` to an even address switches to ARM state; a 16-bit `pop` cannot restore `LR` | Used an odd Thumb resume address or `b.w`; used `pop.w {r0, lr}` |
| Zero-area boundaries | A mapping table separates the two low-address slots, so they cannot be treated as continuous free space | Placed stage 1, stage 2, the constant pool, and the wrapper source in separate slots and checked every boundary byte by byte |

## Final PBBM30 Approach

### Operating Structure

The final approach retains the three core ideas of the original project:

1. RAM-only SBL.
2. Storage-medium type adaptation.
3. Modify the aboot callsite and call the stock unlock setter.

The hook point, execution carrier, and callsite patch were all redesigned.

### Memory Layout

| Address | Content |
| --- | --- |
| `0x80430B0` | APPSBL boot function entry; writes `b.w 0x804F7F8` |
| `0x804F7F8` | Stage 1; copies the wrapper using SBL's built-in `memcpy` |
| `0x804F698` | Stage 2; patches the aboot callsite and restores the SBL boot function prologue |
| `0x804F924` | Constant pool used by the stages |
| `0x8056540` | Source location of the 92-byte ARM wrapper |
| `0x8F6A7800` | Runtime location of the wrapper in the aboot filesz zero area |
| `0x8F60100C` | aboot keymaster loader callsite |
| `0x8F601010` | Return address of the original callsite |
| `0x80430B4` | Address after the original SBL boot function prologue, where stage 2 resumes execution |

### Execution Flow

```text
9008 / Firehose
  -> Upload the hooked SBL and copier to DDR
  -> Copier maps the SBL according to its ELF PT_LOAD segments
  -> The SBL APPSBL entry branches to stage 1
  -> Stage 1 copies the 92-byte wrapper to 0x8F6A7800
  -> Stage 2 changes 0x8F60100C to ARM bl 0x8F6A7800
  -> Stage 2 replays the original boot function prologue and jumps to 0x80430B4
  -> aboot reaches the keymaster loader callsite
  -> Execution enters the wrapper
  -> After the original loader succeeds, call read_device_info / set_main_unlock
  -> bx lr returns to 0x8F601010
  -> The original cmp/blt and the remaining boot flow continue
```

### Wrapper Logic

```c
status = original_keymaster_loader();
if (status < 0)
    return status;

read_device_info(device_info);
set_main_unlock(0, requested_state);
read_device_info(device_info);
return 0;
```

The wrapper is located in aboot's own executable filesz area, so it does not need to call a staged DDR helper across regions. The callsite uses a 4-byte ARM `bl`, so `lr` naturally equals `0x8F601010` when the wrapper is entered. After the wrapper returns, the original `cmp r0, #0` and `blt` do not need to be rewritten.

### Unlock And Relock

Unlock and relock use the same boot chain and differ only in the state value:

| Action | State value |
| --- | ---: |
| unlock | `1` |
| relock | `0` |

The two payloads differ only in the state immediate byte inside the wrapper. Their copiers are identical.

## Usage

1. Extract the complete package.
2. Run 一键安装依赖和驱动.cmd.
3. Enter fresh 9008 mode and connect only the target PBBM30.
4. Run 一键解锁.cmd or 一键回锁.cmd.
5. Keep the device connected until the script finishes, then check the boot properties after restart.

Unlock requires typing `UNLOCK` before launch. Relock displays a risk warning and requires a second confirmation.

Before relocking, restore the PBBM30 stock boot partitions that match this approach. The script does not read or back up `userdata`.

## Offline Checks

Run from the `runtime` directory:

```powershell
.\.venv\Scripts\python.exe -B .\run_action.py unlock --self-check
.\.venv\Scripts\python.exe -B .\run_action.py relock --self-check
```

Verify the RAM artifacts from the project root:

```powershell
python pbbm30_porting\verify_ram_assets.py
```

## Conclusion

The original PBAM00 approach depends on a specific callback structure in the boot table, an executable zero region, and the old aboot call pattern. PBBM30 keeps the same boot chain and stock unlock interface, but those structural assumptions no longer hold.

The final approach restores the unlock path through the following combination:

1. Enter through the SBL APPSBL entry.
2. Use separate small code slots for stage 1 and stage 2.
3. Copy the wrapper into aboot's own executable filesz zero area.
4. Patch the callsite with an original-style 4-byte ARM `bl`.
5. Preserve the original loader, return address, and subsequent error branches.
6. Call the stock `set_main_unlock` to complete persistence.

## Disclaimer

This project is intended only for research and recovery work by device owners or authorized repair personnel. Follow applicable laws and device usage agreements.

Original unlocking solution/script/file By Coolapk@Dev裴月笙 PBBM30 compatibility By Coolapk@儒雅的yy44 This is a public welfare unlocking file; resale for profit is prohibited.
