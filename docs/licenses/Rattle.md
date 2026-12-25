# Rattle 证明示例来源

[Word.antt](../../proofs/Word.antt) 和[相应的规格](../../specs/Word.antt)改编自项目固定版本的 Rattle 示例 `tests/programs/by_hand/atomic`。保留其原子所有权及单步调用证明的结构，改用目标平台的 `usize`，为 nanio 的任务控制字定义状态约束，并分别证明读取、清零、结束与比较交换。

Copyright 2026 Anthropic PBC

该示例按 [Apache License 2.0](Rattle-Apache-2.0.txt) 提供。可在项目校验的 Rattle 源码树中查阅原始文件及随附的 `NOTICE`。
