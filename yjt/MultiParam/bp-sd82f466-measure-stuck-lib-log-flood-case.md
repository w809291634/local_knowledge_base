# ★ 血压测量"卡死"：算法库重复分析日志洪泛 + 第 5 阶段无超时（显示停 21、按键无响应、上位机卡死）

> 适用：SD82F466（Keil C51）多参血压工程；算法库 `AdConvert*.LIB`；UART1 调试口 2 Mbps；
> 上位机 `tools/bp_analyzer`（Python 本地服务 + 网页）。
> 来源：2026-11-30 现场故障 + 当天人为复现 + 用户实测验证。
> 目标：症状、证据、**完整因果链**、**可照做的复现步骤**、实测验证、修复优先级，一条不漏。

---

## 0. 一句话结论

血压测量时如果算法库没有返回 `Measuring_Result_Flag`，状态机就会永远停在第 5 阶段；
而 `MAIN_MENU_EVENT` 每 10ms 仍在调用算法库，对**同一份已经分析完的数据**反复分析并打印约 13 行，
造成约 1300 行/秒的串口洪泛：主控 CPU 被打印+分析占满，20ms 按键任务和 100ms 菜单/显示任务被饿死
→ 显示定格、按键无响应、整机看起来"卡死"；上位机被同一批日志淹死。

**实测结论（2026-11-30）：`BOARD_CONFIG_LIB_DBG_FILTER = 1` 后卡死不再出现，按键可正常操作。**

---

## 1. 涉及模块

| 模块 | 文件 | 作用 |
|---|---|---|
| TMOS 周期任务 | `USER/hal/src/MCU.c` | 注册 20ms 按键、10ms 算法、100ms 状态机/显示、1000ms 电源 |
| 事件分发 | `USER/menu.c` `user_ProcessEvent()` | `MAIN_MENU_EVENT` → 调库 + 算压力；`MAIN_DISP_VOICE_EVENT` → `MenuProgram()` |
| 算法调用入口 | `USER/menu.c` `run_manufacturer_library()` | 除 Free/训练外，所有状态都调 `ADC_ConvertProgram()` |
| 测量状态机 | `USER/menu.c` `MenuProgram()` 第 5 阶段 | 只等 `Measuring_Result_Flag` 才进结果页 |
| 库接口标志 | `USER/AdConvert.h` | `Measuring_Result_Flag`、`Measuring_End_Flag` 等 |
| 打印出口 | `HARDWARE/uart1.c` `putchar()` | 库 printf 的实际出口，等 `SR & 0x04`（TC） |
| 调试开关 | `USER/board/board_config.h` | `BOARD_CONFIG_LIB_DBG_FILTER` |
| 上位机 | `tools/bp_analyzer/` | 串口采集、日志缓冲、网页渲染 |

---

## 2. 症状（现场原始观察）

| 项目 | 现象 |
|---|---|
| 显示 | 停在某个压力值（现场见过 **21**、**24** mmHg），不再刷新 |
| 实际压力 | 已经降到 **1.7**（袖带放空），与显示值不一致 |
| 按键 | 完全无响应，按血压测量键也不退出测量 |
| 串口 | 持续输出**完全相同的** `analysis of data:` 块 |
| 上位机 | 日志和界面完全卡死，不再刷新 |
| 复位 | **不重启**（这点很关键，见 §5.7） |

---

## 3. 现场证据

### 3.1 串口日志：同一块内容原样重复（每块 13 行）

```
analysis of data:dat_tmp1=56350
analysis of data:SPB=8 410 620 6385 5810 0
analysis of data:dat_tmp1=6300
analysis of data:SPB=10 480 720 5440 5215 0
analysis of data:dat_tmp1=4510
analysis of data:SPB=12 486 843 5005 4800 0
analysis of data:dat_tmp1=6650
analysis of data:SPB=14 473 833 4600 4410 0
analysis of data:dat_tmp1=3060
analysis of data:SPB=16 490 883 4225 4055 0
analysis of data:DPB=17 883 516 4055 3890 148
analysis of data:DPB=21 750 383 3330 3065 142
{plotter:0,2}
```

### 3.2 对一份现场抓包文本的统计

| 指标 | 数值 |
|---|---|
| 总行数 | 7873 |
| 完全相同的块数 | 562 |
| 文件大小 | 278,647 字节 |
| 文件内 ANSI 转义（0x1B） | 0（库内 printf 不带颜色码） |
| 每块字节 | 约 496 B |
| 每块行数 | 13～14 行 |

**块内容一字不差 ⇒ 没有新采样数据进来，纯粹在重复计算同一份数据。**

### 3.3 两条状态判据

- 串口出现 `analysis of data:` 说明库确实在做完整体检分析（SPB/DPB 表格计算）；
- 串口始终没有 `bp ok` / `bp fail`，说明应用层的第 5 阶段从未拿到结果、从未进结果页。

---

## 4. 完整因果链（逐步）

### 4.1 触发点：库不返回结果标志，第 5 阶段永远不退出

`USER/menu.c` 第 5 阶段（`NextState_u8 == 0x05`）的退出条件只有一个：

```c
if (Measuring_Result_Flag != 0)
{
    Measuring_Result_Flag = 0;
    ProgramState_u8 = DispResult_State;   /* 只有这里能离开测量 */
    NextState_u8 = 0x01;
    ...
}
```

只要库不置位 `Measuring_Result_Flag`，状态机就**没有超时、没有别的出口**，永远停在这里。
现场当时库分析出的血压是 42/32 这类无效值，很可能库内部判定失败、没有置结果标志。

### 4.2 为什么库会被一直调用

`MCU.c` 注册周期任务：

```c
tmos_start_reload_task( halTaskID,  HAL_KEY_EVENT, 20);        // 20ms 扫键 + usartPoll
tmos_start_reload_task( userTaskID, MAIN_MENU_EVENT, 10);      // 10ms 压力/算法
tmos_start_reload_task( userTaskID, MAIN_DISP_VOICE_EVENT, 100); // 100ms 状态机/显示
```

`user_ProcessEvent()` 每 10ms 执行：

```c
if (task_event & MAIN_MENU_EVENT) {
    run_manufacturer_library();   /* → ADC_ConvertProgram() */
    user_calc_pres();
    ...
}
```

而 `run_manufacturer_library()` 的条件是"**只要不是 Free/训练状态就调库**"，
结果页、失败态、卡住的测量态都在其中：

```c
if ((ProgramState_u8 != Free_State)
    && (ProgramState_u8 != Primary_Training_State)
    && (ProgramState_u8 != Intermediate_Training_State)
    && (ProgramState_u8 != Enhanced_Training_State))
{
    ADC_ConvertProgram();
}
```

### 4.3 为什么每次调用都打印同一块分析结果

- 测量数据已经完整（放气结束、脉搏波缓存已就绪），库每次调用都认为"可以分析"，于是完整跑一遍
  SPB/DPB 表格计算；
- 输入数据没有变化（ADC 没有新样本 / 或该阶段不再采新数据），所以每次算出的结果完全相同；
- 库内部用 printf 输出分析过程，于是**每次调用都打印同样的 13 行**；
- 应用层没有消费结果标志，状态不推进，下一次 10ms 又调一次 → 无限重复。

### 4.4 打印成本（2 Mbps 下）

| 项目 | 数值 |
|---|---|
| 2 Mbps 有效吞吐（8N1，10 bit/字节） | 200,000 字节/秒 |
| 单块 | 约 496 字节 |
| 单次调用打印耗时 | 496 × 10 ÷ 2,000,000 ≈ **2.48 ms** |
| 10ms 调用一次 | 约 **1300 行/秒**、约 50 KB/s |
| 仅打印的 CPU 占比 | 约 **25%**（还要加库内浮点分析） |

`putchar()` 等的是 `UART1->SR & 0x04`，即 **TC（发送完成）**，不是 TXE(0x02)：
每个字符都要等它真正发完，打印时间是波特率下限，CPU 再快也省不掉。

### 4.5 为什么按键无响应

- TMOS 是**协作式调度，没有抢占优先级**，一个任务必须跑完才轮到下一个；
- 按键扫描在 20ms 的 `HAL_KEY_EVENT`，菜单动作在 100ms 的 `MAIN_DISP_VOICE_EVENT`；
- 10ms 的算法任务单次就要 2.48ms 打印 + 库内分析，一旦接近或超过 10ms，
  按键扫描间隔被拉长，短按会被**整段漏掉**；即使扫到，动作也要等 `MenuProgram()` 执行；
- 按键消息 `SYS_EVENT_MSG` 在 `user_ProcessEvent()` 里已是最先处理，
  但这解决不了"HAL 任务本身分不到 CPU"的问题。

### 4.6 为什么显示定格在 21

- 显示刷新在 100ms 的 `MAIN_DISP_VOICE_EVENT` → `MenuProgram()` → `display_pressure(get_user_pressure_value())`；
- 菜单任务同样被算法任务饿死，画面停在最后一次成功刷新的值（21）；
- 同时压力采样值本身也可能不再更新（实际压力已 1.7），显示自然不跟随。

### 4.7 为什么不重启（看门狗没兜住）

- `USER/main.c` 的 `HardwareInit()`：

```c
IWDG_Init(IWDG_Prescaler_32, IWDG_OverTime_6656CLK);  /* 约 6.6s 超时 */
IWDG_ModeSel(IWDG_Mode_Normal);
IWDG_ITCmd(ENABLE);
```

- 工程里**没有 IWDG 中断处理函数**，主循环也**没有喂狗**（只有 `calibration.c` 两处局部喂狗）；
- 对照实验：
  - 在 `putchar` 里加 `while(1)`（主循环真正死等）→ **会被复位**（串口能看到反复上电）；
  - 本次是"主循环还在跑、逻辑卡在状态机"→ **不会复位**。
- 结论：看门狗只能防死循环，防不了这种"逻辑不退出"的卡死，不能当兜底。

### 4.8 为什么上位机完全卡死

- 上位机旧版前端：日志缓冲 5000 行、20ms 刷新一次；
- 每次刷新要逐行删除旧节点、重建 DOM、解析 ANSI 颜色，并读取 `getComputedStyle` / `scrollHeight`
  强制整窗重排；
- 设备以约 1300 行/秒持续输出时，浏览器主线程被占满 → 页面完全不动；
- 这是**渲染被日志量压死**，不是串口反压主控：UART 没有硬件流控，PC 不读不会阻塞 MCU 发送。

### 4.9 因果链总览

```
测量数据完成，库未返回 Measuring_Result_Flag
  → 第 5 阶段无超时，状态机永不退出
    → MAIN_MENU_EVENT 每 10ms 调 ADC_ConvertProgram()
      → 每次都完整分析同一份数据，并 printf 约 13 行
        → 约 2.48ms/次 × 100 次/秒 = 约 25% CPU，再加库内分析
          → 20ms 按键任务、100ms 菜单/显示任务被饿死
            → 显示定格、按键无响应（整机"卡死"）
            → 串口约 1300 行/秒
              → 上位机旧版渲染被压死，页面完全不动
```

---

## 5. 确定性复现方法（可照做）

### 5.1 复现思路

不去猜"库为什么不返回结果"，而是**强制让应用层永远看不到结果标志**：
每次调库后立即把 `Measuring_Result_Flag` 清零，重现"第 5 阶段永远不退出"的条件。

### 5.2 前置条件

| 项目 | 要求 |
|---|---|
| 工程 | `d:\...\01GSR2601016_01GSR2601017_blood_pressure`（Keil C51，`ws.uvproj`） |
| 板子 | SD82F466 血压板 + 袖带 + 气泵，能正常完成一次加压/放气 |
| 串口 | UART1 调试口（CN7），2 Mbps，8N1 |
| 上位机 | `tools/bp_analyzer`，串口连接同一个调试口 |
| 其他插桩 | 确认 `HARDWARE/uart1.c` 里没有 `REPRO_FREEZE` 之类的旧插桩 |

### 5.3 代码改动（只改 `USER/menu.c`）

**(1) 文件顶部加宏**（放在 include 之后的 extern 区附近即可）：

```c
/* ---- 临时复现开关：验证完删除或改 0 ---- */
#define REPRO_NO_RESULT_FLAG   1
```

**(2) 修改 `run_manufacturer_library()`**：

```c
void run_manufacturer_library(void)
{
    if(POWER_SW_STATUS == 0)
    {
        return;
    }

    if((ProgramState_u8 != Free_State)
        &&(ProgramState_u8 != Primary_Training_State)
        &&(ProgramState_u8 != Intermediate_Training_State)
        &&(ProgramState_u8 != Enhanced_Training_State))
    {
        ADC_ConvertProgram();
#if REPRO_NO_RESULT_FLAG
        Measuring_Result_Flag = 0;   /* 复现：永远不让第 5 阶段看到结果标志 */
#endif
    }
}
```

说明：`Measuring_Result_Flag` 已在 `USER/AdConvert.h` 里 `extern` 声明，`menu.c` 可直接访问；
清零发生在每次调库之后、同一个 10ms 任务内，100ms 的 `MenuProgram()` 看不到它。

### 5.4 编译与烧录

1. Keil 打开 `ws.uvproj`，Rebuild，确认 0 error；
2. 下载到板子（若命令行 `UV4.exe` 提示需要管理员权限，用 Keil IDE 下载即可）；
3. 打开串口终端/上位机，2 Mbps 连接。

### 5.5 操作步骤

1. 上电，等开机流程结束；
2. 按血压测量键，正常开始加压；
3. 等待加压、放气流程走完（袖带放空）；
4. 观察串口与屏幕。

### 5.6 复现成功判据（逐条对照）

| 判据 | 预期 |
|---|---|
| 串口 | 开始重复输出同一块 `analysis of data:`（13 行），速率约每 10ms 一块 |
| 屏幕 | 停在最后一次压力值（可能是 21、24 等）不再刷新 |
| 实际压力 | 袖带已放空，显示值与实际不符 |
| 按键 | 按测量键/其它键无响应 |
| 上位机 | 几分钟内日志界面完全卡死 |
| 复位 | 不重启 |
| 日志统计 | 抓 5～10 秒文本，应看到数百个完全相同的块 |

### 5.7 恢复

把 `REPRO_NO_RESULT_FLAG` 改 `0` 或删除宏与 `#if` 段，重新编译烧录。

### 5.8 注意事项

- 该复现会让串口持续洪泛，跑几分钟足够判断，不要长时间挂机；
- 上位机若用旧版（5000 行 + 20ms 全量渲染）会被卡死，属于预期现象；
- 若复现时按键仍然可用，说明现场按键失效另有原因，需要再查（本实验可区分这一点）。

---

## 6. 实测验证（修复方向）

2026-11-30 用户操作：

1. 打开 `USER/board/board_config.h`，把 `BOARD_CONFIG_LIB_DBG_FILTER` 从 `0` 改为 `1`；
2. 重新编译烧录，重复测量；
3. 结果：**卡死不再出现，按键可正常操作**。

原因：库内 `analysis of data:` / `{plotter:x,y}` 全部被 `uart1.c` 的过滤逻辑丢弃，
单次调用不再有约 2.48ms 的打印开销，CPU 让出给按键/显示任务；
应用层日志（`[I/MU]`、`bp ok` 等）不受影响。

---

## 7. 修复优先级

### P0-1 泄气测量超时兜底（已实现，2026-11-30）

离开第 5 阶段只依赖库的 `Measuring_Result_Flag`，必须加应用层兜底。
经评估最终**只用时间条件**（不用低压门限，避免"库刚要出结果被提前切走"的误判）：

```c
/* 泄气测量等待算法库结果的超时时长（ms）：
 * 从阶段 0x03 停泵放气（泄气测量开始）计时；到时仍拿不到结果就按失败处理，
 * 切到结果页并显示错误，避免状态机永久卡在测量阶段。
 * 调整超时只改这个宏即可。 */
#define BOARD_CONFIG_BP_RESULT_TIMEOUT_MS      (120000UL)
```

- `MenuProgram()` 静态变量区新增 `static uint32_t result_wait_tick = 0;`
- 阶段 0x03 起点记录：`result_wait_tick = get_systick();`
- 阶段 0x05 入口先检查：

```c
else if (NextState_u8 == 0x05){
    /* 超时兜底（时长见 BOARD_CONFIG_BP_RESULT_TIMEOUT_MS）：拿不到库结果就直接切结果页 */
    if ((Measuring_Result_Flag == 0)
        && ((uint32_t)(get_systick() - result_wait_tick) >= BOARD_CONFIG_BP_RESULT_TIMEOUT_MS))
    {
        log_e("bp timeout");
        dispaly_error(1);
        ProgramState_u8 = DispResult_State;
        NextState_u8 = 0x01;
        break;
    }
    /* 原有逻辑 */
}
```

说明：

- 计时起点是**阶段 0x03 停泵开始放气**（泄气测量开始）的时刻，
  超时预算包含后续 0x04 放气到位和 0x05 采脉波两段；
- **为什么不用低压门限**：库在 10ms 任务里运行、`MenuProgram()` 在 100ms 任务里检查，
  压力刚降到门限以下时库可能还要几百毫秒才置结果标志，短窗口容易误判成失败，
  出现"结果算出来了却显示错误"；只用时间条件把窗口拉到足够宽；
- 不再重复开阀/停泵/清标志：进结果页后 `DispResult_State` 自己会 `both_valves_open()`，
  泵在阶段 3 已停，结果页 60 秒后自动回 Free，按键也能正常退出；
- 只打一条 `bp timeout`，不增加新的日志洪泛；
- 注意：进结果页后 `run_manufacturer_library()` 仍会被调用（它只排除 Free/训练），
  要彻底停止调库需配合 P0-2 的状态白名单；开启 `LIB_DBG_FILTER=1` 后已无打印洪泛。

### P0-2 限制算法库调用范围

```c
if ((ProgramState_u8 == Measuring_State)
    && ((NextState_u8 == 0x01) || (NextState_u8 == 0x02) || (NextState_u8 == 0x05)))
{
    ADC_ConvertProgram();
}
```

保守做法：先只排除 `DispResult_State`、`Sleep_State`。

### P0-3 关闭库内部打印（已实测有效）

```c
#define BOARD_CONFIG_LIB_DBG_FILTER     (1)
```

### P1 降低算法任务频率（可选）

`MAIN_MENU_EVENT` 10ms → 20ms；ADC 采样在中断里，改的是库处理频率，需回归血压结果。

### P2 上位机健壮性（工具侧）

渲染合并到 100ms、批量删除、DocumentFragment、缓存行高、最大行数可调（默认 10000）。
这是防御，不替代 P0。

### P3 完善看门狗（不能解决本问题）

去掉 `IWDG_ITCmd(ENABLE)` 或补中断处理，并在主循环显式喂狗；
但它只能防死循环，防不了"状态机不退出"。

---

## 8. 数字汇总

| 项目 | 数值 |
|---|---|
| 2 Mbps 有效吞吐 | 200,000 B/s |
| 单块日志 | 约 496 B / 13 行 |
| 单次调用打印耗时 | 约 2.48 ms |
| 调用周期 | 10 ms |
| 打印速率 | 约 1300 行/s、50 KB/s |
| 仅打印 CPU 占比 | 约 25% |
| 现场抓包 | 7873 行 / 562 块 / 278,647 B |

---

## 9. 误判记录（避免下次重查）

1. **2 Mbps 本身没问题**：系统时钟 32 MHz（IHRC/1），UART 分频 SBRT=4094 → 精确 2 Mbps；
   库头文件 `<=250000` 的宏注释只是"fsys=2 MHz 时"的示例，不代表本工程上限。
2. **`putchar` 等的是 TC（0x04），不是 TXE（0x02）**；正常时每字节约 5µs；
   UART 无硬件流控，PC 卡死不反压主控。
3. **UART1 接收中断里的 `while (RXNE == RESET)`** 只在非调试配置（`DEBUG_UART_ENABLE=0`）启用，
   本次调试配置下不参与。
4. **上位机卡死是渲染被日志洪泛压死**，不是串口链路问题；关掉库打印后两边都恢复。
5. **"不重启"不能当成"没死"**：本次主循环一直活着，所以看门狗不会复位；
   判断要看串口是否还在输出。

---

## 10. 相关文件（工程内）

- `USER/hal/src/MCU.c`：任务周期注册
- `USER/menu.c`：`user_ProcessEvent()`、`MenuProgram()`、`run_manufacturer_library()`
- `USER/AdConvert.h`：`Measuring_Result_Flag`、`Measuring_End_Flag`
- `USER/board/board_config.h`：`BOARD_CONFIG_LIB_DBG_FILTER`
- `HARDWARE/uart1.c`：`putchar()` / `uart1_write()`（TC 忙等）
- `USER/main.c`：IWDG 初始化
- `tools/bp_analyzer/`：上位机

---

## 11. 遗留与待办

- 库为什么在该数据下不置 `Measuring_Result_Flag`（SBP 42 / DBP 32 等无效值）尚未查明；
  应用层超时是兜底，不是根因修复。
- 加压失败时袖带已放空（实际 1.7），说明泵/阀动作正常，卡的是软件流程。
- 待落地：P0-2 状态白名单、P0-3 过滤开关（保持 `1`）、正常测量回归；
  P0-1 兜底已实现（2026-11-30）：仅用超时 `BOARD_CONFIG_BP_RESULT_TIMEOUT_MS`，
  从阶段 0x03 泄气测量开始计时；刻意不加低压门限，避免误判。

---

## 关键词

血压计 / SD82F466 / Keil C51 / AdConvert.LIB / 日志洪泛 / TMOS 协作式调度 / 按键无响应 /
显示定格 / 上位机卡死 / BOARD_CONFIG_LIB_DBG_FILTER / Measuring_Result_Flag / 看门狗 / 串口 2Mbps /
确定性复现 / REPRO_NO_RESULT_FLAG
