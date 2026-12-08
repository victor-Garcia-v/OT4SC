---
name: version-management
description: 基于 0o444 只读内容寻址对象库与 Git Worktree 的四角色不可变版本快照、演化树、非破坏性恢复/分叉与五维对比。
---

# 版本管理、只读对象库与五维对比

先读[数据契约](references/data-contract.md)。负责维护 `versions/` 目录下的四角色不可变历史版本（`native`、`annotated`、`experimental`、`optimized`）、`analysis/08_versions/` 与 `analysis.json` 中的 `versions[]`。

## 不可变性与操作流程

1. **只读内容寻址对象库**：调用 `scripts/version_manager.py snapshot` 将源码去重归档至 `versions/objects/<sha[:2]>/<sha>`（OS 级 `0o444` 只读，不创建可写硬链接），并将快照元数据文件全部锁为只读。
2. **完整性与只读性核验**：调用 `scripts/version_manager.py verify` 核验所有对象 SHA-256 与只读权限；调用 `storage-stats` 查看去重节省空间。
3. **非破坏性恢复与任意历史版本分叉**：调用 `restore` 将历史版本物化为独立可写工作副本（自动检测脏工作树并禁止覆盖原源码/对象库/已有快照）；调用 `fork` 从任意历史版本创建平行优化分支；Git 仓库支持 `worktree-add / worktree-list / worktree-remove`。
4. **五维对比**：调用 `compare` 输出源码 Diff、算法节点、数据流布局、带可比性检查的性能耗时与正确性五维对照，并在工作台「版本管理」页展示自适应边框的演化树。

## 交付

交付校验通过的不可变快照、`versions/index.json`、五维对比结果与演化树视图。
