# 领域、语言和平台适配器约定

适配器是按具体项目选用的工具或脚本，不要求统一框架或强制安装依赖。

## 输入与输出

输入包括 source_root、源码版本、允许的分析范围、构建信息，以及可选运行命令/输入配置。输出为可合并到 analysis.json 的实体列表和 gaps；适配器不能自己将未执行的命令标为 observed。

推荐能力声明：`static_symbols`、`source_locations`、`static_calls`、`stage_timing`、`runtime_calls`、`data_access`、`hardware_counters`。没有声明的能力不能默认为可用；失败时返回影响范围，不生成零值充当测量结果。

## 选择示例

| 场景 | 候选工具 | 边界 |
|---|---|---|
| C/C++ | compilation database、Clang、编译器符号 | 宏、模板、虚调用和运行时选择需要额外证据 |
| Python | AST、cProfile、显式阶段计时 | 动态分发及本地扩展需单独处理 |
| Fortran | 编译器报告、语言服务器、符号与采样 | 预处理、模块和数组别名影响静态分析 |
| Linux CPU | 阶段计时、perf、平台计数器工具 | 权限、采样丢失及多路复用需要记录 |
| GPU | 平台 profiler、设备事件 | 异步执行、数据传输与同步必须明确 |
| MPI | rank 级计时、通信事件、MPI profiler | 全局时间不能直接使用 rank 时间之和 |

上述为可选工具类别，不代表工具包已经实现这些适配器。先复用用户现有环境。新增适配器必须用一个小型真实项目验证其输出能追溯到文件或运行记录；不能仅检查字段存在。
