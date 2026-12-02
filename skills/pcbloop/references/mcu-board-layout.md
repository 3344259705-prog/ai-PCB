# STM32 与 51 系列主控板的布局参考

用于设计新主控板、审查已有布局，或在继续布线前核对最小系统。选最接近本轮问题的一两个样本。优先用当前器件手册、封装和板叠层确定要求，再从样板提取摆放关系和可核验的设计决定。

## 从其他 PCB Skill 借鉴的检查

| 来源 | 在本项目里怎样用 |
| --- | --- |
| [pcb-layout-design](https://github.com/studio-edul/pcb-layout-skill/blob/main/skills/pcb-layout-design/SKILL.md) | 写入前列出相邻焊盘、应隔开的器件或网络及机械禁布区。能量化时记录单位、测量端点与限值来源。制造核验按交付版本检查导出的铜层、阻焊、丝印和钻孔。 |
| [PCB-Agent-Teams 的 draw-pcb](https://github.com/Zane456/PCB-Agent-Teams/blob/main/.claude/skills/draw-pcb/SKILL.md) | 将插头方向和插拔空间、Pin 1、封装手性与布线通道作为布局检查项。返修从当前布局接着改具体问题，铺铜后再看实际填充和回流。该仓库的流程按其许可阅读参考。 |
| [kicad-happy](https://github.com/aklofas/kicad-happy/blob/main/skills/kicad/SKILL.md) | 分别记录原理图意图、PCB 引脚分配、实际铜连通和制造输出。外部分析器用来提供线索，最终以适用的原生 CAD 检查和实际连接核对为准。 |

## 已查看的源文件

KiCad 的数量来自固定提交的 PCB 源文件。线段数是源文件记录数，随 CAD 分段和合并变化。Altium 样本的数量来自原生 `Components6/Data`。作者的实板经历、源文件静态核对、原生 DRC 和本次实测分别记录。

| 样本 | 源文件观察与可学之处 |
| --- | --- |
| [df-pill，STM32F103C8Tx](https://github.com/epchain/df-pill/tree/81b969e65d4da92e09bfd792473f16e52884fbc2/device/df-pill) | LQFP48，两层，63 个封装、930 段线、93 个过孔。`VDDA` 连接 U2.9、C6 1 µF、C7 10 nF 和 P2.1，`GNDA` 与 `GNDD` 的连接经 JP2 处理。适合追踪模拟电源、USB 与外部供电路径、BOOT0 和晶振。分地属于这块板的设计选择。 |
| [Cobalt F405 飞控](https://github.com/msaribekyan/cobalt-f405/tree/a9bd25bef040d648fa96930a144dbb7b34532626/src/hardware/pcb) | LQFP64，两层，75 个封装、528 段线、77 个过孔。可读 SPI1 到 IMU、SPI2 到 OSD、SPI3 到 Flash 的分组，以及 SWD 测试点。U1.31 和 U1.47 在此提交各是单焊盘 `unconnected` 网，均无走线记录。将 VCAP 作为优先审查项，按实际稳压器配置对照 ST 数据手册。 |
| [AT89S52 开发板](https://github.com/SteveLRojas/AT89S52_dev_board/tree/a8de224928baadde20126dd73dbcd0b5f9be5fdf) | AT89S52-24PU，DIP40，两层，26 个封装、386 段线、8 个过孔。IC1.6/7/8/9 分别到 ISP 的 J7.1/9/7/5。P3.0/P3.1 则连 CH340G。适合学习如何分开追踪编程与串口通信。该板保存了顶层 +5V 与底层 GND 填铜。 |
| [Doodle Snake，STC89C52](https://github.com/xiabingquan/Doodle_Snake/tree/8f0530d7b9448543bda3fbb6514f4fe49fda99a2) | Altium 工程包含原理图、PCB 和自定义库。PCB 有 40 个元件记录，均在顶面，包括 DIP40、LCD1 的 20 针排针和语音模块。适合从按键、显示和外壳位置反推布局，再按 STC 手册核对下载电路。当前静态检查覆盖工程引用与元件清单。 |
| [AT89s51-dev-board](https://github.com/21shravan/AT89s51-dev-board/tree/e440fddcbfd44d7a5d039898bee7793d1b113d6e) | 两层，44 个封装、339 段线、23 个过孔。仓库文字混用 AT89S51 和 AT89S52，原理图与 PCB 都使用通用值 `AT89x51xxP`。适合做料号审查练习，实际选型先用 BOM、芯片标识和数据手册确定。 |

经典参照还可读 [ST NUCLEO-F401RE 的 MB1136 设计包](https://www.st.com/en/evaluation-tools/nucleo-f401re.html#cad-resources) 和 [嘉立创的 STC89C52 学习板](https://wiki.lceda.cn/zh-hans/course-projects/mcu51/89c52-study-board/circuit-design.html)。Nucleo 按板号和修订查看 ST-LINK、目标 MCU、供电选择及扩展接口。学习板适合看显示、按键和核心电路的功能分区。

## 实际绘制和审查顺序

1. **先核器件与最小系统。** 锁定厂家、完整料号、封装和目标接口。STM32 按型号核 VDD/VSS、VDDA/VSSA、适用的 VBAT/VCAP、时钟、NRST、启动模式与 SWD。STM32F103 与 STM32F405 的供电和启动要求分别确认。F405 正常稳压配置对照数据手册的 VCAP 电容和 ESR，并逐焊盘确认。 [ST AN2586](https://www.st.com/resource/en/application_note/an2586-getting-started-with-stm32f10xxx-hardware-development-stmicroelectronics.pdf) · [ST AN4488](https://www.st.com/resource/en/application_note/an4488-getting-started-with-stm32f4xxxx-mcu-hardware-development-stmicroelectronics.pdf) · [STM32F405 数据手册](https://www.st.com/resource/en/datasheet/stm32f405rg.pdf)
2. **把 51 系列的下载路径画明白。** AT89S52 的串行编程使用 P1.5/P1.6/P1.7 和高电平 RST，串口通信使用 P3.0/P3.1。检查 EA/VPP 对启动模式的影响，P0 作开漏 GPIO 时按实际负载核上拉。STC89C52RC 系列按当前型号手册核 UART ISP、进入下载的上电时序和电平。注意 STC 同系列的封装和芯片版本差异。 [Microchip AT89S52 手册](https://ww1.microchip.com/downloads/en/DeviceDoc/doc1919.pdf) · [STC 原厂手册](https://www.stcmicro.com/datasheet/STC89C51RC-cn.pdf)
3. **先定机械位置，再摆关键回路。** 板框、安装孔、外部接口和可操作空间先定。围绕 MCU 的实际电源脚和地回路放去耦，沿晶振脚布晶体和负载电容，再安排下载口、接口保护和其余器件。负载电容、USB 走线约束、地参考和间距根据本次的器件、叠层及制造规则确定。用焊盘与走线路径核对关键回路，记录实际约束和依据。
4. **分开验收原理图、实际铜图和制板输出。** 逐脚核对，按目标板实际叠层检查回流、地铜颈和换层，重铺后看实际连通。目标 CAD 运行适用的 ERC/DRC。需要交付制板文件时，再检查板框、钻孔和制造层。有实板任务时把供电、启动和首次下载单独记录，交付按现有 [A～F 记录](checkpoint-and-handoff.md)汇报。

例如 Cobalt F405 的 `OSC_IN` 和 `OSC_OUT` 都在 `F.Cu`，各有 0 个过孔，按网络累计的直线段分别为 7.760 mm 和 4.817 mm。这个计数含电容支路，可用来找换层与绕线。评估晶振回路时还需核对实际焊盘间路径、回流、晶体负载规格和寄生电容。

具体的焊盘间路径量测和两层、四层板的布局对照见[摆放和走线](placement-routing.md)。
